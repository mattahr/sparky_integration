"""Tests for Sparky's binary sensors."""

from __future__ import annotations

from homeassistant.components.binary_sensor import BinarySensorDeviceClass
from homeassistant.const import ATTR_DEVICE_CLASS, STATE_OFF, STATE_ON, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
import pytest
from pytest_homeassistant.common import MockConfigEntry

from .fake_sparky import FakeSparky
from .helpers import state

COMPONENTS = (
    "panel",
    "edge_internal",
    "edge_external",
    "crowdsec",
    "appsec",
    "authelia",
)


@pytest.mark.usefixtures("init_integration")
async def test_binary_sensors_follow_summary(hass: HomeAssistant) -> None:
    """Protection is a problem sensor; each component is a running sensor."""
    protection = state(hass, "binary_sensor", "protection")
    assert protection.state == STATE_OFF
    assert protection.attributes[ATTR_DEVICE_CLASS] == BinarySensorDeviceClass.PROBLEM
    assert state(hass, "binary_sensor", "internet_traffic").state == STATE_ON
    for component in COMPONENTS:
        found = state(hass, "binary_sensor", f"component_{component}")
        assert found.state == STATE_ON, component
        assert found.attributes[ATTR_DEVICE_CLASS] == BinarySensorDeviceClass.RUNNING


@pytest.mark.usefixtures("init_integration")
async def test_protection_not_ok_is_a_problem(
    hass: HomeAssistant, fake_sparky: FakeSparky, entry: MockConfigEntry
) -> None:
    """protection_ok false turns the problem sensor on."""
    fake_sparky.state.summary["protection_ok"] = False
    fake_sparky.state.summary["internet_on"] = False
    fake_sparky.state.summary["components"]["crowdsec"]["ok"] = False
    await entry.runtime_data.summary.async_refresh()
    await hass.async_block_till_done()
    assert state(hass, "binary_sensor", "protection").state == STATE_ON
    assert state(hass, "binary_sensor", "internet_traffic").state == STATE_OFF
    assert state(hass, "binary_sensor", "component_crowdsec").state == STATE_OFF


@pytest.mark.usefixtures("init_integration")
async def test_component_null_is_unknown(
    hass: HomeAssistant, fake_sparky: FakeSparky, entry: MockConfigEntry
) -> None:
    """`ok: null`, a missing component or a wrong type is unknown."""
    components = fake_sparky.state.summary["components"]
    components["appsec"]["ok"] = None
    del components["authelia"]
    components["panel"] = "up"
    fake_sparky.state.summary["protection_ok"] = "yes"
    await entry.runtime_data.summary.async_refresh()
    await hass.async_block_till_done()
    for key in ("component_appsec", "component_authelia", "component_panel"):
        assert state(hass, "binary_sensor", key).state == STATE_UNKNOWN, key
    assert state(hass, "binary_sensor", "protection").state == STATE_UNKNOWN
    assert state(hass, "binary_sensor", "component_crowdsec").state == STATE_ON
