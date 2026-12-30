"""Tests for the Notices event entity."""

from __future__ import annotations

from homeassistant.core import HomeAssistant
import pytest
from pytest_homeassistant.common import MockConfigEntry

from .fake_sparky import FakeSparky
from .helpers import entity_id, record, wait_for

FIELDS = (
    "id",
    "kind",
    "subject",
    "address",
    "message",
    "at",
    "test",
    "country",
    "network_owner",
    "requests_last_hour",
    "stopped_last_hour",
    "replayed",
)


async def _connected(entry: MockConfigEntry, fake: FakeSparky) -> None:
    await fake.state.wait_for_streams(1)
    await wait_for(lambda: entry.runtime_data.stream.connected)


@pytest.mark.usefixtures("init_integration")
async def test_live_notice_fires_event_with_level(
    hass: HomeAssistant, fake_sparky: FakeSparky, entry: MockConfigEntry
) -> None:
    """A notice on the stream becomes an event with the notice's level."""
    await _connected(entry, fake_sparky)
    events = record(hass, entity_id(hass, "event", "notices"))
    notice = fake_sparky.state.add_notice(
        kind="anomaly", level="critical", address="203.0.113.9"
    )
    await fake_sparky.state.send_notice(notice)
    await wait_for(lambda: len(events) == 1)

    attributes = events[0].attributes
    assert attributes["event_type"] == "critical"
    assert attributes["event_types"] == ["info", "warning", "critical"]
    for field in FIELDS[:-1]:
        assert attributes[field] == notice[field], field
    assert attributes["country"] == "SE"
    assert attributes["requests_last_hour"] == 120
    assert attributes["replayed"] is False
    assert events[0].name == "sparky.example.org Notices"


@pytest.mark.usefixtures("init_integration")
async def test_unknown_kind_still_fires(
    hass: HomeAssistant, fake_sparky: FakeSparky, entry: MockConfigEntry
) -> None:
    """A new kind passes through; an unknown level counts as a warning."""
    await _connected(entry, fake_sparky)
    events = record(hass, entity_id(hass, "event", "notices"))
    notice = fake_sparky.state.add_notice(kind="brand_new_kind", level="emergency")
    del notice["subject"]
    # An older Sparky does not send these; a value that is not plain is dropped.
    for field in ("country", "requests_last_hour", "stopped_last_hour"):
        del notice[field]
    notice["network_owner"] = {"name": "Example Net"}
    notice["extra"] = {"nested": True}
    await fake_sparky.state.send_notice(notice)
    await wait_for(lambda: len(events) == 1)

    attributes = events[0].attributes
    assert attributes["event_type"] == "warning"
    assert attributes["kind"] == "brand_new_kind"
    assert attributes["subject"] is None
    for field in FIELDS[7:11]:
        assert attributes[field] is None, field
    assert "extra" not in attributes


@pytest.mark.usefixtures("init_integration")
async def test_bad_notice_is_skipped(
    hass: HomeAssistant, fake_sparky: FakeSparky, entry: MockConfigEntry
) -> None:
    """A notice without an id, or data that is not JSON, does not stop the stream."""
    await _connected(entry, fake_sparky)
    events = record(hass, entity_id(hass, "event", "notices"))
    await fake_sparky.state.send("notice", "not json")
    await fake_sparky.state.send("notice", {"kind": "anomaly", "level": "info"})
    notice = fake_sparky.state.add_notice(level="info")
    await fake_sparky.state.send_notice(notice)
    await wait_for(lambda: len(events) == 1)
    assert events[0].attributes["id"] == notice["id"]
    assert entry.runtime_data.stream.connected
