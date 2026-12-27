"""The stream of notices and changes from /api/v1/events.

At every connection the stream first opens /api/v1/events, then catches up
on missed notices with /api/v1/notices while Sparky's events wait in the
connection. A notice is delivered only when its id is higher than the last
one delivered, so nothing comes twice. The last id is stored, so it also
holds across restarts of Home Assistant. The very first time, the latest id
is read before the stream opens, and nothing older is delivered.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import contextlib
from datetime import datetime, timedelta
import json
import logging
from typing import Any

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .api import (
    SparkyAuthError,
    SparkyCertificateError,
    SparkyClient,
    SparkyError,
    SparkyKeyBlocked,
    SparkyRateLimited,
)
from .const import (
    BLOCKED_RETRY_DELAY,
    DOMAIN,
    NOTICE_PAGE,
    REPLAYED_AFTER,
    STREAM_BACKOFF_MAX,
    STREAM_BACKOFF_MIN,
)
from .coordinator import auth_retry
from .models import SparkyConfigEntry
from .repairs import report_error, report_success

_LOGGER = logging.getLogger(__name__)

STORE_VERSION = 1
STREAM_TASK = f"{DOMAIN} stream"

# A stream that stayed open this long starts the backoff over.
STABLE_AFTER = timedelta(seconds=30)

type NoticeCallback = Callable[[dict[str, Any], bool], None]
type ChangedCallback = Callable[[str], None]


def signal_connection(entry_id: str) -> str:
    """The dispatcher signal for a change of the stream's connection."""
    return f"{DOMAIN}_{entry_id}_stream"


def notice_store(hass: HomeAssistant, entry_id: str) -> Store[dict[str, Any]]:
    """The store that keeps the last notice id of an entry."""
    return Store(hass, STORE_VERSION, f"{DOMAIN}.{entry_id}.notices")


def _notice_id(notice: dict[str, Any]) -> int | None:
    value = notice.get("id")
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _json_object(data: str) -> dict[str, Any] | None:
    try:
        value = json.loads(data)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


class NoticeStream:
    """Keep /api/v1/events open, and catch up on what was missed."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: SparkyConfigEntry,
        client: SparkyClient,
        store: Store[dict[str, Any]],
        on_notice: NoticeCallback,
        on_changed: ChangedCallback,
    ) -> None:
        """Set up the stream; `start` connects."""
        self._hass = hass
        self._entry = entry
        self._client = client
        self._store = store
        self._on_notice = on_notice
        self._on_changed = on_changed
        self._auth = auth_retry(hass, entry.entry_id)
        self._last_id: int | None = None
        self._connected = False
        self._opened_at: datetime | None = None
        self._retry_at: datetime | None = None
        self._task: asyncio.Task[None] | None = None

    @property
    def connected(self) -> bool:
        """True while the stream is open and caught up."""
        return self._connected

    @property
    def retry_at(self) -> datetime | None:
        """When the stream opens again, while it waits after an error."""
        return self._retry_at

    @property
    def last_id(self) -> int | None:
        """The id of the last notice delivered."""
        return self._last_id

    async def start(self) -> None:
        """Read the last id, and keep the stream open in the background."""
        stored = await self._store.async_load() or {}
        last_id = stored.get("last_id")
        if isinstance(last_id, int) and not isinstance(last_id, bool):
            self._last_id = last_id
        self._task = self._entry.async_create_background_task(
            self._hass, self._run(), f"{STREAM_TASK} {self._entry.entry_id}"
        )

    async def stop(self) -> None:
        """Close the stream."""
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                if (current := asyncio.current_task()) and current.cancelling():
                    raise
            self._task = None
        self._set_connected(False)

    async def _run(self) -> None:
        backoff = STREAM_BACKOFF_MIN
        while True:
            delay: float | None = None
            try:
                await self._listen()
            except SparkyRateLimited as err:
                delay = err.retry_after
            except SparkyKeyBlocked as err:
                report_error(self._hass, self._entry, err)
                delay = BLOCKED_RETRY_DELAY
            except SparkyAuthError:
                if self._auth.failed():
                    self._entry.async_start_reauth(self._hass)
                    delay = BLOCKED_RETRY_DELAY
                else:
                    delay = self._auth.wait()
            except SparkyCertificateError as err:
                report_error(self._hass, self._entry, err)
                delay = BLOCKED_RETRY_DELAY
            except SparkyError as err:
                report_error(self._hass, self._entry, err)
                _LOGGER.debug("The stream from Sparky stopped: %s", err)
            except Exception:
                _LOGGER.exception("Unexpected error in the stream from Sparky")
            self._set_connected(False)
            if delay is None:
                opened = self._opened_at
                if opened is not None and dt_util.utcnow() - opened >= STABLE_AFTER:
                    backoff = STREAM_BACKOFF_MIN
                delay = backoff
                backoff = min(backoff * 2, STREAM_BACKOFF_MAX)
            _LOGGER.debug("Opening the stream from Sparky again in %s s", delay)
            await self._sleep(delay)

    async def _listen(self) -> None:
        """Open the stream, catch up, and handle events until it ends."""
        self._opened_at = None
        if self._last_id is None:
            # The very first connection starts at the latest notice. It is read
            # before the stream opens, so a notice made meanwhile is caught up.
            self._last_id = await self._latest_id()
            await self._save()
        # Close the stream at once if catching up fails, not when it is
        # collected.
        async with contextlib.aclosing(self._client.events()) as events:
            async for event, data in events:
                if event == "open":
                    self._opened_at = dt_util.utcnow()
                    await self._catch_up()
                    self._auth.succeeded()
                    report_success(self._hass, self._entry)
                    self._set_connected(True)
                elif event == "notice":
                    notice = _json_object(data)
                    if notice is not None and self._deliver(notice, replayed=False):
                        await self._save()
                elif event == "changed":
                    changed = _json_object(data)
                    kind = changed.get("kind") if changed else None
                    if isinstance(kind, str):
                        self._on_changed(kind)

    async def _latest_id(self) -> int:
        latest = await self._client.notices(after=None, limit=1)
        ids = [i for notice in latest if (i := _notice_id(notice)) is not None]
        return max(ids, default=0)

    async def _catch_up(self) -> None:
        """Fetch what was missed, page by page; save once per page."""
        delivered = False
        while True:
            before = self._last_id
            page = await self._client.notices(after=self._last_id, limit=NOTICE_PAGE)
            for notice in sorted(
                (n for n in page if _notice_id(n) is not None),
                key=lambda n: _notice_id(n) or 0,
            ):
                delivered |= self._deliver(notice, replayed=self._is_old(notice))
            if self._last_id != before:
                await self._save()
            if len(page) < NOTICE_PAGE or self._last_id == before:
                break
        if not delivered:
            await self._follow_restarted_ids()

    async def _follow_restarted_ids(self) -> None:
        """Start over at Sparky's latest id when its ids are below ours.

        Otherwise a Sparky whose notices start over from 1 would stay silent
        until its ids passed the stored one.
        """
        newest = await self._latest_id()
        if self._last_id is not None and newest < self._last_id:
            _LOGGER.info(
                "Sparky's notice ids start over at %s, below %s", newest, self._last_id
            )
            self._last_id = newest
            await self._save()

    def _deliver(self, notice: dict[str, Any], *, replayed: bool) -> bool:
        """Pass on a notice above the last id; the caller saves the id."""
        notice_id = _notice_id(notice)
        if notice_id is None or (
            self._last_id is not None and notice_id <= self._last_id
        ):
            return False
        self._last_id = notice_id
        self._on_notice(notice, replayed)
        return True

    @staticmethod
    def _is_old(notice: dict[str, Any]) -> bool:
        """True when a caught-up notice is older than 2 minutes, or undated."""
        at = notice.get("at")
        when = dt_util.parse_datetime(at) if isinstance(at, str) else None
        if when is None or when.tzinfo is None:
            return True
        return dt_util.utcnow() - when > REPLAYED_AFTER

    async def _save(self) -> None:
        await self._store.async_save({"last_id": self._last_id})

    async def _sleep(self, seconds: float) -> None:
        """Wait on Home Assistant's clock, so that tests can move it."""
        future: asyncio.Future[None] = self._hass.loop.create_future()

        @callback
        def _wake(_now: datetime) -> None:
            if not future.done():
                future.set_result(None)

        cancel = async_call_later(self._hass, seconds, _wake)
        self._retry_at = dt_util.utcnow() + timedelta(seconds=seconds)
        try:
            await future
        finally:
            self._retry_at = None
            cancel()

    @callback
    def _set_connected(self, connected: bool) -> None:
        if connected != self._connected:
            self._connected = connected
            async_dispatcher_send(self._hass, signal_connection(self._entry.entry_id))
