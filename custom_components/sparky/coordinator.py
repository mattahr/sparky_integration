"""The coordinators: the summary, the slower hosts, and the statistics."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from http import HTTPStatus
import logging
from typing import TYPE_CHECKING, Any

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.debounce import Debouncer
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util
from homeassistant.util.hass_dict import HassKey

from .api import (
    SparkyAuthError,
    SparkyClient,
    SparkyError,
    SparkyKeyBlocked,
    SparkyRateLimited,
    SparkyUnavailable,
    sparky_id,
)
from .const import (
    AUTH_RETRY_DELAY,
    BLOCKED_RETRY_DELAY,
    DOMAIN,
    FAST_REFRESH_COOLDOWN,
    PERIODS,
    SLOW_INTERVAL,
    STATISTICS_INTERVAL,
    SUMMARY_INTERVAL,
)
from .repairs import report_error, report_success

if TYPE_CHECKING:
    from .models import SparkyConfigEntry, SparkyData

_LOGGER = logging.getLogger(__name__)

DATA_AUTH: HassKey[dict[str, AuthRetry]] = HassKey(f"{DOMAIN}_auth")


@dataclass
class AuthRetry:
    """Remember a 401, so that a second one 30 s later asks for a new key.

    It lives outside the config entry's runtime data, so that it also
    counts across retries of the setup.
    """

    first_failure: datetime | None = field(default=None)

    def failed(self) -> bool:
        """Note a 401, and return True when it is time for a new key."""
        now = dt_util.utcnow()
        if self.first_failure is None:
            self.first_failure = now
            return False
        return now - self.first_failure >= timedelta(seconds=AUTH_RETRY_DELAY - 1)

    def wait(self) -> float:
        """Return how long until the key is tried again."""
        if self.first_failure is None:
            return AUTH_RETRY_DELAY
        passed = (dt_util.utcnow() - self.first_failure).total_seconds()
        return max(AUTH_RETRY_DELAY - passed, 1.0)

    def succeeded(self) -> None:
        """Forget the 401: the key works."""
        self.first_failure = None


def auth_retry(hass: HomeAssistant, entry_id: str) -> AuthRetry:
    """Return the 401 memory of an entry."""
    return hass.data.setdefault(DATA_AUTH, {}).setdefault(entry_id, AuthRetry())


@dataclass
class SlowData:
    """The answers that change slowly."""

    hosts: dict[str, Any]


@dataclass
class StatisticsData:
    """The answers for the longer periods, and the versions."""

    # By Sparky's name for the period: `1d`, `1w` and `1m`.
    traffic: dict[str, dict[str, Any]]
    countries: dict[str, dict[str, Any]]
    updates: dict[str, Any]


class SparkyCoordinator[DataT](DataUpdateCoordinator[DataT]):
    """A coordinator that turns Sparky's errors into Home Assistant's."""

    config_entry: SparkyConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: SparkyConfigEntry,
        client: SparkyClient,
        *,
        name: str,
        update_interval: timedelta,
        request_refresh_debouncer: Debouncer | None = None,
    ) -> None:
        """Set up the coordinator for one entry."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=name,
            update_interval=update_interval,
            request_refresh_debouncer=request_refresh_debouncer,
            always_update=False,
        )
        self.client = client
        self._auth = auth_retry(hass, entry.entry_id)
        self._quiet_until: datetime | None = None

    async def _async_fetch(self) -> DataT:
        raise NotImplementedError

    async def _async_update_data(self) -> DataT:
        try:
            data = await self._async_fetch()
        except SparkyError as err:
            report_error(self.hass, self.config_entry, err)
            raise self._failure(err) from err
        self._auth.succeeded()
        self._quiet_until = None
        report_success(self.hass, self.config_entry)
        return data

    def _failure(self, err: SparkyError) -> Exception:
        """Return Home Assistant's error for one of Sparky's."""
        if isinstance(err, SparkyAuthError):
            if self._auth.failed():
                return ConfigEntryAuthFailed(
                    translation_domain=DOMAIN, translation_key="auth_failed"
                )
            return UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="auth_retry",
                retry_after=self._auth.wait(),
            )
        if isinstance(err, SparkyRateLimited):
            self._quiet(err.retry_after)
            return UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="rate_limited",
                translation_placeholders={"seconds": str(round(err.retry_after))},
                retry_after=err.retry_after,
            )
        if isinstance(err, SparkyKeyBlocked):
            self._quiet(BLOCKED_RETRY_DELAY)
            return UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="key_blocked",
                translation_placeholders={"code": err.code},
                retry_after=BLOCKED_RETRY_DELAY,
            )
        if isinstance(err, SparkyUnavailable):
            return UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="unavailable",
                translation_placeholders={"code": err.code},
            )
        return UpdateFailed(
            translation_domain=DOMAIN,
            translation_key="update_failed",
            translation_placeholders={"error": err.message},
        )

    def _quiet(self, seconds: float) -> None:
        self._quiet_until = dt_util.utcnow() + timedelta(seconds=seconds)

    @property
    def quiet(self) -> bool:
        """True while Sparky has asked to wait."""
        return self._quiet_until is not None and dt_util.utcnow() < self._quiet_until


class SummaryCoordinator(SparkyCoordinator[dict[str, Any]]):
    """Read /api/v1/summary every 30 s, and sooner when the stream says so."""

    def __init__(
        self, hass: HomeAssistant, entry: SparkyConfigEntry, client: SparkyClient
    ) -> None:
        """Set up the summary updates."""
        super().__init__(
            hass,
            entry,
            client,
            name=f"{DOMAIN} summary",
            update_interval=SUMMARY_INTERVAL,
            request_refresh_debouncer=Debouncer(
                hass, _LOGGER, cooldown=FAST_REFRESH_COOLDOWN, immediate=True
            ),
        )

    async def _async_fetch(self) -> dict[str, Any]:
        summary = await self.client.summary()
        self._update_device_version(summary.get("version"))
        return summary

    async def request_fast_refresh(self) -> None:
        """Read the summary soon, at most once every 5 s."""
        if self.quiet:
            return
        await self.async_request_refresh()

    @callback
    def _update_device_version(self, version: Any) -> None:
        if not isinstance(version, str) or self.config_entry.unique_id is None:
            return
        registry = dr.async_get(self.hass)
        device = registry.async_get_device_by_identifier(
            (DOMAIN, self.config_entry.unique_id), self.config_entry.entry_id
        )
        if device is not None and device.sw_version != version:
            registry.async_update_device(device.id, sw_version=version)


class SlowCoordinator(SparkyCoordinator[SlowData]):
    """Read the key and the hosts every 5 minutes."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: SparkyConfigEntry,
        client: SparkyClient,
        data: SparkyData,
    ) -> None:
        """Set up the slow updates; the key's answer goes to `data.key_info`."""
        super().__init__(
            hass,
            entry,
            client,
            name=f"{DOMAIN} hosts",
            update_interval=SLOW_INTERVAL,
        )
        self._runtime = data

    async def _async_fetch(self) -> SlowData:
        key_info = await self.client.key()
        found = sparky_id(key_info)
        if found is None or found != self.config_entry.unique_id:
            # Fail closed: an answer without this Sparky's id is another Sparky.
            # At runtime the reload stops the coordinators and the stream, and
            # the setup then fails with the same error.
            if self.config_entry.state is ConfigEntryState.LOADED:
                self.hass.config_entries.async_schedule_reload(
                    self.config_entry.entry_id
                )
            raise ConfigEntryError(
                translation_domain=DOMAIN, translation_key="wrong_sparky"
            )
        self._runtime.key_info = key_info
        return SlowData(hosts=await self.client.hosts("1h"))


class StatisticsCoordinator(SparkyCoordinator[StatisticsData]):
    """Read the longer periods and the versions every 15 minutes."""

    def __init__(
        self, hass: HomeAssistant, entry: SparkyConfigEntry, client: SparkyClient
    ) -> None:
        """Set up the updates of the statistics."""
        super().__init__(
            hass,
            entry,
            client,
            name=f"{DOMAIN} statistics",
            update_interval=STATISTICS_INTERVAL,
        )

    async def _async_fetch(self) -> StatisticsData:
        return StatisticsData(
            traffic={period: await self.client.traffic(period) for period in PERIODS},
            countries={
                period: await self.client.countries(period) for period in PERIODS
            },
            updates=await self._updates(),
        )

    async def _updates(self) -> dict[str, Any]:
        try:
            return await self.client.updates()
        except SparkyError as err:
            # A Sparky from before /api/v1/updates: the rest still works.
            if err.status == HTTPStatus.NOT_FOUND:
                return {}
            raise
