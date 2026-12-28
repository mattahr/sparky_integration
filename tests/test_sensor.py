"""Tests for Sparky's sensors and the updates behind them."""

from __future__ import annotations

import copy

from freezegun.api import FrozenDateTimeFactory
from homeassistant.components.sensor import SensorDeviceClass, SensorStateClass
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import (
    ATTR_DEVICE_CLASS,
    ATTR_UNIT_OF_MEASUREMENT,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
import pytest
from pytest_homeassistant.common import MockConfigEntry

from custom_components.sparky.const import DOMAIN

from .fake_sparky import KEY_INFO, SPARKY_ID, FakeSparky
from .helpers import advance, entity_id, state, wait_for

ATTR_STATE_CLASS = "state_class"
COUNTRIES = "/api/v1/countries"


@pytest.fixture
def run_stream() -> bool:
    """These tests move the clock; the stream has its own tests."""
    return False


# key: (state, unit, device class)
EXPECTED = {
    "requests_last_hour": ("812", "requests", None),
    "stopped_last_hour": ("37", "requests", None),
    "server_errors_last_hour": ("0", "requests", None),
    "signed_in_last_hour": ("120", "requests", None),
    "response_time_p95": ("210", "ms", SensorDeviceClass.DURATION),
    "active_bans": ("1834", "bans", None),
    "certificates_expiring": ("0", "certificates", None),
    "certificates_failing": ("0", "certificates", None),
    "hosts_with_problems": ("0", "hosts", None),
    "unread_notices": ("2", "notices", None),
    "unread_critical_notices": ("0", "notices", None),
    "requests_last_day": ("19500", "requests", None),
    "stopped_last_day": ("410", "requests", None),
    "server_errors_last_day": ("3", "requests", None),
    "signed_in_last_day": ("2100", "requests", None),
    "new_bans_last_day": ("14", "bans", None),
    "response_time_p95_last_day": ("190", "ms", SensorDeviceClass.DURATION),
    "countries_last_day": ("3", "countries", None),
    "countries_last_month": ("3", "countries", None),
    "known_vulnerabilities": ("0", "vulnerabilities", None),
}


@pytest.mark.usefixtures("init_integration")
async def test_sensors_follow_summary(hass: HomeAssistant) -> None:
    """With the contract's example, each sensor has its value, unit and class."""
    for key, (value, unit, device_class) in EXPECTED.items():
        found = state(hass, "sensor", key)
        assert found.state == value, key
        assert found.attributes.get(ATTR_UNIT_OF_MEASUREMENT) == unit, key
        assert found.attributes.get(ATTR_DEVICE_CLASS) == device_class, key
        assert found.attributes.get(ATTR_STATE_CLASS) == SensorStateClass.MEASUREMENT

    expiry = state(hass, "sensor", "next_certificate_expiry")
    assert expiry.state == "2027-02-01T00:00:00+00:00"
    assert expiry.attributes[ATTR_DEVICE_CLASS] == SensorDeviceClass.TIMESTAMP
    backup = state(hass, "sensor", "last_backup")
    assert backup.state == "2026-12-27T02:30:40+00:00"

    disk = state(hass, "sensor", "disk_free")
    assert disk.attributes[ATTR_UNIT_OF_MEASUREMENT] == "GB"
    assert float(disk.state) == pytest.approx(52.35, abs=0.01)
    assert er.async_get(hass).async_get(disk.entity_id).entity_category == "diagnostic"

    assert state(hass, "sensor", "active_bans").attributes["by_origin"] == {
        "scenario": 12,
        "appsec": 3,
        "manual": 2,
        "trap": 5,
        "central": 1812,
        "lists": 0,
        "console": 0,
        "other": 0,
    }
    assert state(hass, "sensor", "countries_last_day").attributes["top"] == [
        {"code": "SE", "requests": 15000},
        {"code": "DE", "requests": 900},
        {"code": "US", "requests": 450},
    ]


@pytest.mark.usefixtures("init_integration")
async def test_device_has_version_and_address(
    hass: HomeAssistant, fake_sparky: FakeSparky, entry: MockConfigEntry
) -> None:
    """All entities belong to one Sparky device."""
    device = dr.async_get(hass).async_get_device_by_identifier(
        (DOMAIN, SPARKY_ID), entry.entry_id
    )
    assert device is not None
    assert device.name == "sparky.example.org"
    assert device.manufacturer == "Sparky"
    assert device.sw_version == "1.4.0"
    assert device.configuration_url == fake_sparky.url

    fake_sparky.state.summary["version"] = "1.5.0"
    await entry.runtime_data.summary.async_refresh()
    await hass.async_block_till_done()
    device = dr.async_get(hass).async_get_device_by_identifier(
        (DOMAIN, SPARKY_ID), entry.entry_id
    )
    assert device.sw_version == "1.5.0"


@pytest.mark.usefixtures("init_integration")
async def test_missing_or_wrong_fields_make_unknown(
    hass: HomeAssistant, fake_sparky: FakeSparky, entry: MockConfigEntry
) -> None:
    """Something outside the contract makes a sensor unknown, nothing worse."""
    summary = fake_sparky.state.summary
    summary["last_hour"]["requests"] = None
    summary["last_hour"]["p95_ms"] = "fast"
    summary["last_hour"]["stopped"] = True
    del summary["bans"]
    summary["certificates"]["next_expiry"] = "soon"
    summary["notices"] = []
    summary["something_new"] = {"answer": 42}
    coordinator = entry.runtime_data.summary
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    assert coordinator.last_update_success
    for key in (
        "requests_last_hour",
        "response_time_p95",
        "stopped_last_hour",
        "active_bans",
        "next_certificate_expiry",
        "unread_notices",
    ):
        assert state(hass, "sensor", key).state == STATE_UNKNOWN, key
    assert state(hass, "sensor", "server_errors_last_hour").state == "0"
    assert "by_origin" not in state(hass, "sensor", "active_bans").attributes

    # An answer that is not an object at all fails the update, and the next
    # good answer brings the sensors back.
    fake_sparky.state.summary = ["not", "an", "object"]  # type: ignore[assignment]
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert not coordinator.last_update_success
    assert state(hass, "sensor", "server_errors_last_hour").state == STATE_UNAVAILABLE

    fake_sparky.state.summary = {"last_hour": {"server_errors": 4}}
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert coordinator.last_update_success
    assert state(hass, "sensor", "server_errors_last_hour").state == "4"


@pytest.mark.usefixtures("init_integration")
async def test_host_entities_are_disabled_by_default(
    hass: HomeAssistant, fake_sparky: FakeSparky, entry: MockConfigEntry
) -> None:
    """The entities per host exist, switched off, also for new hosts."""
    registry = er.async_get(hass)
    for platform, key in (
        ("sensor", "host_3_requests"),
        ("sensor", "host_3_response_time_p95"),
        ("binary_sensor", "host_3_problem"),
    ):
        found = registry.async_get(entity_id(hass, platform, key))
        assert found.disabled_by is er.RegistryEntryDisabler.INTEGRATION
        assert hass.states.get(found.entity_id) is None

    fake_sparky.state.hosts["hosts"].append(
        {"id": 4, "name": "wiki.example.org", "requests": 5, "p95_ms": 80}
    )
    await entry.runtime_data.slow.async_refresh()
    await hass.async_block_till_done()
    found = registry.async_get(entity_id(hass, "sensor", "host_4_requests"))
    assert found.disabled_by is er.RegistryEntryDisabler.INTEGRATION


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "init_integration")
async def test_host_entities_when_enabled(
    hass: HomeAssistant, fake_sparky: FakeSparky, entry: MockConfigEntry
) -> None:
    """Switched on, the host entities follow /api/v1/hosts."""
    requests = state(hass, "sensor", "host_3_requests")
    assert requests.state == "1200"
    assert requests.name == "sparky.example.org moln.example.org requests"
    assert state(hass, "sensor", "host_3_response_time_p95").state == "180"
    assert state(hass, "binary_sensor", "host_3_problem").state == "off"

    fake_sparky.state.hosts["hosts"][0]["problem"] = {
        "no_answer": 2,
        "app_errors": 0,
        "last": "2026-12-27T10:20:00Z",
    }
    await entry.runtime_data.slow.async_refresh()
    await hass.async_block_till_done()
    problem = state(hass, "binary_sensor", "host_3_problem")
    assert problem.state == "on"
    assert problem.attributes["no_answer"] == 2

    fake_sparky.state.hosts["hosts"] = []
    await entry.runtime_data.slow.async_refresh()
    await hass.async_block_till_done()
    assert state(hass, "sensor", "host_3_requests").state == STATE_UNAVAILABLE


@pytest.mark.usefixtures("init_integration")
async def test_401_twice_starts_reauth(
    hass: HomeAssistant,
    fake_sparky: FakeSparky,
    entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A 401 is tried again after 30 s; a second 401 asks for a new key."""
    fake_sparky.state.key = "sparky_revoked"
    await advance(hass, freezer, 31)
    assert state(hass, "sensor", "requests_last_hour").state == STATE_UNAVAILABLE
    assert not list(entry.async_get_active_flows(hass, {SOURCE_REAUTH}))
    calls = len(fake_sparky.state.calls("/api/v1/summary"))

    await advance(hass, freezer, 15)
    assert len(fake_sparky.state.calls("/api/v1/summary")) == calls

    await advance(hass, freezer, 16)
    assert len(fake_sparky.state.calls("/api/v1/summary")) == calls + 1
    flows = entry.async_get_active_flows(hass, {SOURCE_REAUTH})
    assert len(list(flows)) == 1


@pytest.mark.usefixtures("init_integration")
async def test_401_once_does_not_start_reauth(
    hass: HomeAssistant,
    fake_sparky: FakeSparky,
    entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A single 401 that goes away again does not ask for a new key."""
    fake_sparky.state.fail("/api/v1/summary", 401, "unauthenticated", times=1)
    await advance(hass, freezer, 31)
    assert state(hass, "sensor", "requests_last_hour").state == STATE_UNAVAILABLE
    await advance(hass, freezer, 31)
    assert state(hass, "sensor", "requests_last_hour").state == "812"
    fake_sparky.state.fail("/api/v1/summary", 401, "unauthenticated", times=1)
    await advance(hass, freezer, 31)
    assert not list(entry.async_get_active_flows(hass, {SOURCE_REAUTH}))


@pytest.mark.usefixtures("init_integration")
async def test_429_waits_retry_after(
    hass: HomeAssistant, fake_sparky: FakeSparky, freezer: FrozenDateTimeFactory
) -> None:
    """A 429 waits as long as Sparky says, not the usual 30 s."""
    fake_sparky.state.fail(
        "/api/v1/summary", 429, "rate_limited", retry_after="120", times=1
    )
    await advance(hass, freezer, 31)
    calls = len(fake_sparky.state.calls("/api/v1/summary"))
    assert state(hass, "sensor", "requests_last_hour").state == STATE_UNAVAILABLE

    await advance(hass, freezer, 60)
    assert len(fake_sparky.state.calls("/api/v1/summary")) == calls

    await advance(hass, freezer, 61)
    assert len(fake_sparky.state.calls("/api/v1/summary")) == calls + 1
    assert state(hass, "sensor", "requests_last_hour").state == "812"


@pytest.mark.usefixtures("init_integration")
async def test_unreachable_makes_sensors_unavailable(
    hass: HomeAssistant,
    fake_sparky: FakeSparky,
    entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A network error makes the sensors unavailable until Sparky answers."""
    fake_sparky.state.fail("/api/v1/summary", 503, "unavailable", times=1)
    await advance(hass, freezer, 31)
    assert state(hass, "sensor", "requests_last_hour").state == STATE_UNAVAILABLE
    await advance(hass, freezer, 31)
    assert state(hass, "sensor", "requests_last_hour").state == "812"


@pytest.mark.parametrize(
    "sparky",
    [
        {"name": "sparky.example.org"},
        {"id": None, "name": "sparky.example.org"},
        {"id": "0" * 32, "name": "sparky.example.org"},
    ],
    ids=["missing", "null", "different"],
)
async def test_missing_or_wrong_sparky_id_fails_closed(
    hass: HomeAssistant,
    fake_sparky: FakeSparky,
    entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    sparky: dict[str, str | None],
) -> None:
    """Only this Sparky's id is accepted, at setup and later; then all stops."""
    answer = copy.deepcopy(KEY_INFO) | {"sparky": sparky}
    fake_sparky.state.key_answer = answer
    entry.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert entry.error_reason_translation_key == "wrong_sparky"
    assert "another Sparky" in (entry.reason or "")
    assert fake_sparky.state.calls("/api/v1/summary") == []

    # Later: the same Sparky first, then an answer without its id.
    fake_sparky.state.key_answer = None
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    await wait_for(lambda: entry.runtime_data.stream.connected)
    fake_sparky.state.key_answer = answer
    await entry.runtime_data.slow.async_refresh()
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert entry.error_reason_translation_key == "wrong_sparky"

    # Nothing keeps polling, and no stream stays open.
    seen = len(fake_sparky.state.requests)
    await advance(hass, freezer, 600)
    assert len(fake_sparky.state.requests) == seen
    await wait_for(lambda: not fake_sparky.state.streams)


async def test_each_period_has_its_own_figures(
    hass: HomeAssistant, fake_sparky: FakeSparky, entry: MockConfigEntry
) -> None:
    """The day, the week and the month are asked for and kept apart."""
    for period, requests in (("1d", 10), ("1w", 70), ("1m", 300)):
        fake_sparky.state.traffic[period] = {"totals": {"requests": requests}}
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    for name, requests in (("day", "10"), ("week", "70"), ("month", "300")):
        assert state(hass, "sensor", f"requests_last_{name}").state == requests
        assert state(hass, "sensor", f"new_bans_last_{name}").state == STATE_UNKNOWN
    asked = [seen.query["period"] for seen in fake_sparky.state.calls(COUNTRIES)]
    assert sorted(asked) == ["1d", "1m", "1w"]


@pytest.mark.usefixtures("init_integration")
async def test_versions_and_updates(
    hass: HomeAssistant, fake_sparky: FakeSparky, entry: MockConfigEntry
) -> None:
    """The versions, the age of what is fetched, and a failed fetch."""
    assert state(hass, "sensor", "crowdsec_version").state == "v1.7.4"
    rules = state(hass, "sensor", "crowdsec_rules_updated")
    assert rules.state == "2026-12-27T04:00:12+00:00"
    assert rules.attributes[ATTR_DEVICE_CLASS] == SensorDeviceClass.TIMESTAMP
    assert rules.attributes["automatic"] is True
    assert rules.attributes["last_try_ok"] is True
    assert state(hass, "sensor", "bot_list_updated").state == STATE_UNKNOWN
    problem = state(hass, "binary_sensor", "fetch_problem")
    assert problem.state == "off"

    fake_sparky.state.updates["sources"]["crowdsec_rules"]["ok"] = False
    fake_sparky.state.updates["versions"]["crowdsec"] = None
    await entry.runtime_data.statistics.async_refresh()
    await hass.async_block_till_done()
    problem = state(hass, "binary_sensor", "fetch_problem")
    assert problem.state == "on"
    assert problem.attributes["failed"] == ["crowdsec_rules"]
    assert state(hass, "sensor", "crowdsec_version").state == STATE_UNKNOWN


@pytest.mark.parametrize(
    ("path", "status", "requests", "version"),
    [
        # A Sparky without the path: only its own sensors are unknown.
        ("/api/v1/updates", 404, "19500", STATE_UNKNOWN),
        ("/api/v1/traffic", 503, STATE_UNAVAILABLE, STATE_UNAVAILABLE),
    ],
)
async def test_the_rest_works_without_the_statistics(
    hass: HomeAssistant,
    fake_sparky: FakeSparky,
    entry: MockConfigEntry,
    path: str,
    status: int,
    requests: str,
    version: str,
) -> None:
    """A failure in the statistics does not stop the setup."""
    fake_sparky.state.fail(path, status, "error")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert state(hass, "sensor", "requests_last_hour").state == "812"
    assert state(hass, "sensor", "requests_last_day").state == requests
    assert state(hass, "sensor", "crowdsec_version").state == version
