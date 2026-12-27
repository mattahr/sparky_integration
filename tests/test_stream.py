"""Tests for the stream of notices and changes."""

from __future__ import annotations

import datetime as dt
from typing import Any

from freezegun.api import FrozenDateTimeFactory
from homeassistant.config_entries import SOURCE_REAUTH
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from pytest_homeassistant.common import MockConfigEntry

from custom_components.sparky.stream import NoticeStream

from .fake_sparky import FakeSparky, utc_iso
from .helpers import advance, entity_id, record, settle, state, wait_for


def _stream(entry: MockConfigEntry) -> NoticeStream:
    return entry.runtime_data.stream


def _store(entry: MockConfigEntry) -> str:
    return f"sparky.{entry.entry_id}.notices"


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await settle(hass)


def _ago(seconds: float) -> str:
    return utc_iso(dt.datetime.now(dt.UTC) - dt.timedelta(seconds=seconds))


async def test_reconnect_catches_up_without_duplicates(
    hass: HomeAssistant,
    fake_sparky: FakeSparky,
    entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    init_integration: MockConfigEntry,
    hass_storage: dict[str, Any],
) -> None:
    """Sparky restarts mid-stream: each missed notice comes once, no duplicates."""
    events = record(hass, entity_id(hass, "event", "notices"))
    connection = record(hass, entity_id(hass, "binary_sensor", "stream"))
    assert state(hass, "binary_sensor", "stream").state == STATE_ON

    first = fake_sparky.state.add_notice()
    await fake_sparky.state.send_notice(first)
    await wait_for(lambda: len(events) == 1)

    # Sparky restarts. Two notices arrive while the stream is down.
    await fake_sparky.state.close_streams()
    await wait_for(lambda: not _stream(entry).connected)
    assert state(hass, "binary_sensor", "stream").state == STATE_OFF
    second = fake_sparky.state.add_notice(kind="anomaly")
    third = fake_sparky.state.add_notice(kind="home_banned", level="critical")

    await advance(hass, freezer, 1)
    await wait_for(lambda: fake_sparky.state.stream_connections == 2)
    await wait_for(lambda: _stream(entry).connected)
    # Sparky sends one of them on the new stream too, then a new one.
    await fake_sparky.state.send_notice(third)
    fourth = fake_sparky.state.add_notice()
    await fake_sparky.state.send_notice(fourth)
    await wait_for(lambda: len(events) == 4)
    await settle(hass)

    assert [event.attributes["id"] for event in events] == [
        first["id"],
        second["id"],
        third["id"],
        fourth["id"],
    ]
    assert [event.attributes["replayed"] for event in events] == [False] * 4
    assert [event.attributes["event_type"] for event in events] == [
        "warning",
        "warning",
        "critical",
        "warning",
    ]
    assert [item.state for item in connection] == [STATE_OFF, STATE_ON]
    assert hass_storage[_store(entry)]["data"] == {"last_id": fourth["id"]}


async def test_old_caught_up_notice_is_replayed(
    hass: HomeAssistant,
    fake_sparky: FakeSparky,
    entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    init_integration: MockConfigEntry,
) -> None:
    """A notice fetched afterwards and older than 2 minutes is `replayed`."""
    events = record(hass, entity_id(hass, "event", "notices"))
    await fake_sparky.state.close_streams()
    await wait_for(lambda: not _stream(entry).connected)
    old = fake_sparky.state.add_notice(at=_ago(600))
    recent = fake_sparky.state.add_notice(at=_ago(30))
    unknown = fake_sparky.state.add_notice(at="yesterday")

    await advance(hass, freezer, 1)
    await wait_for(lambda: len(events) == 3)
    replayed = {e.attributes["id"]: e.attributes["replayed"] for e in events}
    assert replayed == {old["id"]: True, recent["id"]: False, unknown["id"]: True}


async def test_first_connect_does_not_replay_history(
    hass: HomeAssistant,
    fake_sparky: FakeSparky,
    entry: MockConfigEntry,
    hass_storage: dict[str, Any],
) -> None:
    """The very first connection starts at the latest notice."""
    for _ in range(3):
        latest = fake_sparky.state.add_notice(at=_ago(10))
    await _setup(hass, entry)
    await wait_for(lambda: _stream(entry).connected)
    assert state(hass, "event", "notices").state == STATE_UNKNOWN
    assert hass_storage[_store(entry)]["data"] == {"last_id": latest["id"]}
    assert fake_sparky.state.calls("/api/v1/notices")[0].query == {"limit": "1"}

    events = record(hass, entity_id(hass, "event", "notices"))
    new = fake_sparky.state.add_notice()
    await fake_sparky.state.send_notice(new)
    await wait_for(lambda: len(events) == 1)
    assert events[0].attributes["id"] == new["id"]


async def test_first_connect_without_notices(
    hass: HomeAssistant,
    fake_sparky: FakeSparky,
    entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    hass_storage: dict[str, Any],
) -> None:
    """With no notices yet, everything after the first connection counts."""
    await _setup(hass, entry)
    await wait_for(lambda: _stream(entry).connected)
    assert hass_storage[_store(entry)]["data"] == {"last_id": 0}

    events = record(hass, entity_id(hass, "event", "notices"))
    await fake_sparky.state.close_streams()
    await wait_for(lambda: not _stream(entry).connected)
    missed = fake_sparky.state.add_notice()
    await advance(hass, freezer, 1)
    await wait_for(lambda: len(events) == 1)
    assert events[0].attributes["id"] == missed["id"]


async def test_paging_past_200(
    hass: HomeAssistant,
    fake_sparky: FakeSparky,
    entry: MockConfigEntry,
    hass_storage: dict[str, Any],
) -> None:
    """Catching up reads page after page until a page has fewer than 200."""
    hass_storage[_store(entry)] = {
        "version": 1,
        "minor_version": 1,
        "key": _store(entry),
        "data": {"last_id": 812},
    }
    for _ in range(450):
        fake_sparky.state.add_notice(at=_ago(3600))
    entry.add_to_hass(hass)
    states = record(hass, "event.sparky_example_org_notices")
    assert await hass.config_entries.async_setup(entry.entry_id)
    await wait_for(lambda: _stream(entry).connected)
    await settle(hass)

    events = [s for s in states if s.state != STATE_UNKNOWN]
    assert len(events) == 450
    assert [e.attributes["id"] for e in events] == list(range(813, 1263))
    assert all(e.attributes["replayed"] for e in events)
    assert [seen.query for seen in fake_sparky.state.calls("/api/v1/notices")] == [
        {"after": "812", "limit": "200"},
        {"after": "1012", "limit": "200"},
        {"after": "1212", "limit": "200"},
    ]
    assert hass_storage[_store(entry)]["data"] == {"last_id": 1262}


async def test_notice_ids_that_start_over_are_followed(
    hass: HomeAssistant,
    fake_sparky: FakeSparky,
    entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    hass_storage: dict[str, Any],
) -> None:
    """A Sparky whose notice ids start over does not go silent."""
    hass_storage[_store(entry)] = {
        "version": 1,
        "minor_version": 1,
        "key": _store(entry),
        "data": {"last_id": 5000},
    }
    fake_sparky.state.add_notice()  # id 813, below the stored 5000
    await _setup(hass, entry)
    await wait_for(lambda: _stream(entry).connected)
    assert hass_storage[_store(entry)]["data"] == {"last_id": 813}

    events = record(hass, entity_id(hass, "event", "notices"))
    new = fake_sparky.state.add_notice()
    await fake_sparky.state.send_notice(new)
    await wait_for(lambda: len(events) == 1)


async def test_stream_429_backs_off_without_reauth(
    hass: HomeAssistant,
    fake_sparky: FakeSparky,
    entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A 429 waits Retry-After and never asks for a new key."""
    fake_sparky.state.fail(
        "/api/v1/events", 429, "rate_limited", retry_after="60", times=1
    )
    await _setup(hass, entry)
    await wait_for(lambda: _stream(entry).retry_at is not None)
    assert not _stream(entry).connected
    assert _stream(entry).retry_at == dt.datetime.now(dt.UTC) + dt.timedelta(seconds=60)

    await advance(hass, freezer, 30)
    assert len(fake_sparky.state.calls("/api/v1/events")) == 1
    await advance(hass, freezer, 31)
    await wait_for(lambda: _stream(entry).connected)
    assert len(fake_sparky.state.calls("/api/v1/events")) == 2
    assert not list(entry.async_get_active_flows(hass, {SOURCE_REAUTH}))


async def test_stream_401_twice_starts_reauth(
    hass: HomeAssistant,
    fake_sparky: FakeSparky,
    entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A 401 on the stream is tried again after 30 s, then a new key is asked.

    The rule is shared with the coordinators: a good answer anywhere starts it
    over. Here the summary asks to wait meanwhile, so only the stream counts.
    """
    fake_sparky.state.fail("/api/v1/events", 401, "unauthenticated")
    await _setup(hass, entry)
    await wait_for(lambda: _stream(entry).retry_at is not None)
    fake_sparky.state.fail("/api/v1/summary", 429, "rate_limited", retry_after="600")
    assert len(fake_sparky.state.calls("/api/v1/events")) == 1
    assert not list(entry.async_get_active_flows(hass, {SOURCE_REAUTH}))

    await advance(hass, freezer, 31)
    await wait_for(lambda: len(fake_sparky.state.calls("/api/v1/events")) == 2)
    await wait_for(lambda: _stream(entry).retry_at is not None)
    await settle(hass)
    assert len(list(entry.async_get_active_flows(hass, {SOURCE_REAUTH}))) == 1
    assert _stream(entry).retry_at == dt.datetime.now(dt.UTC) + dt.timedelta(
        seconds=300
    )


async def test_changed_status_triggers_fast_refresh(
    hass: HomeAssistant,
    fake_sparky: FakeSparky,
    entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    init_integration: MockConfigEntry,
) -> None:
    """`changed` with status, bans or traffic reads the summary, at most every 5 s."""

    def summaries() -> int:
        return len(fake_sparky.state.calls("/api/v1/summary"))

    before = summaries()
    await fake_sparky.state.send("changed", {"kind": "status"})
    await wait_for(lambda: summaries() == before + 1)

    await fake_sparky.state.send("changed", {"kind": "bans"})
    await fake_sparky.state.send("changed", {"kind": "traffic"})
    await fake_sparky.state.send("changed", {"kind": "notices"})
    await settle(hass)
    assert summaries() == before + 1
    await advance(hass, freezer, 6)
    await wait_for(lambda: summaries() == before + 2)

    await fake_sparky.state.send("changed", {"kind": "notices"})
    await fake_sparky.state.send("changed", {"kind": "something_new"})
    await advance(hass, freezer, 6)
    assert summaries() == before + 2

    # While Sparky asks to wait, a change does not read the summary early.
    fake_sparky.state.fail("/api/v1/summary", 429, "rate_limited", retry_after="120")
    await fake_sparky.state.send("changed", {"kind": "status"})
    await wait_for(lambda: summaries() == before + 3)
    await settle(hass)
    await fake_sparky.state.send("changed", {"kind": "status"})
    await advance(hass, freezer, 6)
    assert summaries() == before + 3
