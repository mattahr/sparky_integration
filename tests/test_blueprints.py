"""Tests for the two blueprints."""

from __future__ import annotations

import asyncio
from pathlib import Path
import re
from typing import Any

from homeassistant.components.automation.config import AUTOMATION_BLUEPRINT_SCHEMA
from homeassistant.components.blueprint import Blueprint, BlueprintInputs
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.setup import async_setup_component
from homeassistant.util.yaml import load_yaml_dict
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_mock_service

from .fake_sparky import FakeSparky
from .helpers import entity_id, settle, state as state_of, wait_for, wake

BLUEPRINTS = Path(__file__).parent.parent / "blueprints/automation/sparky"
SOURCE = (
    "https://github.com/mattahr/sparky_integration/blob/main/"
    "blueprints/automation/sparky/{name}"
)


def _load(name: str) -> Blueprint:
    path = BLUEPRINTS / name
    return Blueprint(
        load_yaml_dict(str(path)),
        path=str(path),
        expected_domain="automation",
        schema=AUTOMATION_BLUEPRINT_SCHEMA,
    )


def _actions(config: Any) -> list[str]:
    """Every action named anywhere in a configuration."""
    found: list[str] = []
    if isinstance(config, dict):
        if isinstance(config.get("action"), str):
            found.append(config["action"])
        for value in config.values():
            found.extend(_actions(value))
    elif isinstance(config, list):
        for value in config:
            found.extend(_actions(value))
    return found


async def _automation(hass: HomeAssistant, name: str, inputs: dict[str, Any]) -> None:
    blueprint = _load(name)
    config = BlueprintInputs(
        blueprint,
        {"use_blueprint": {"path": f"sparky/{name}", "input": inputs}},
    )
    config.validate()
    automation = {"id": name, "alias": name, **config.async_substitute()}
    assert await async_setup_component(hass, "automation", {"automation": automation})
    await settle(hass)


@pytest.mark.parametrize(
    ("name", "inputs"),
    [
        (
            "ban_on_notice.yaml",
            {"notices", "min_level", "kinds", "hours", "reason"},
        ),
        (
            "ask_on_phone.yaml",
            {"notices", "notify_service", "min_level", "kinds", "hours", "timeout"},
        ),
    ],
)
def test_blueprints_load(name: str, inputs: set[str]) -> None:
    """Both blueprints load with Home Assistant's loader and call the service."""
    blueprint = _load(name)
    assert set(blueprint.inputs) == inputs
    assert blueprint.metadata["source_url"] == SOURCE.format(name=name)
    assert blueprint.inputs["min_level"]["default"] == "warning"
    assert blueprint.inputs["hours"]["default"] == 4
    assert blueprint.inputs["kinds"]["default"] == []
    assert "sparky.ban_address" in _actions(blueprint.data["actions"])
    [trigger] = blueprint.data["triggers"]
    assert trigger["trigger"] == "event.received"


async def test_ban_on_notice_bans_matching_live_notices(
    hass: HomeAssistant, fake_sparky: FakeSparky, init_integration: MockConfigEntry
) -> None:
    """Only a live notice with an address, of the level and kind, is banned."""
    await _automation(
        hass,
        "ban_on_notice.yaml",
        {
            "notices": entity_id(hass, "event", "notices"),
            "kinds": ["anomaly", "guess_banned", "api_key_wrong_address"],
            "hours": 12,
            "reason": "Home Assistant",
        },
    )
    state = fake_sparky.state
    skipped = [
        state.add_notice(kind="anomaly", level="info", address="203.0.113.1"),
        state.add_notice(kind="service_down", address="203.0.113.2"),
        state.add_notice(kind="anomaly", address=None),
        state.add_notice(kind="anomaly", address="203.0.113.3", test=True),
        state.add_notice(kind="api_key_wrong_address", address="203.0.113.9"),
    ]
    banned = [
        state.add_notice(kind="anomaly", address="203.0.113.4"),
        state.add_notice(kind="guess_banned", level="critical", address="203.0.113.5"),
    ]
    for notice in [*skipped, *banned]:
        await state.send_notice(notice)
    await wait_for(lambda: len(state.bans) == 2)
    await settle(hass)

    assert set(state.bans) == {"203.0.113.4", "203.0.113.5"}
    [first, _] = [s for s in state.calls("/api/v1/bans") if s.method == "POST"]
    assert first.body == {
        "address": "203.0.113.4",
        "hours": 12,
        "reason": "Home Assistant",
    }


async def test_ban_on_notice_skips_replayed(
    hass: HomeAssistant, fake_sparky: FakeSparky, init_integration: MockConfigEntry
) -> None:
    """A notice fetched afterwards does not ban."""
    await _automation(
        hass, "ban_on_notice.yaml", {"notices": entity_id(hass, "event", "notices")}
    )
    stream = init_integration.runtime_data.stream
    await fake_sparky.state.close_streams()
    await wait_for(lambda: not stream.connected)
    old = fake_sparky.state.add_notice(
        kind="anomaly", address="203.0.113.6", at="2026-01-01T00:00:00Z"
    )
    await wake(hass, 2)
    await wait_for(lambda: stream.connected)
    await settle(hass)
    assert stream.last_id == old["id"]
    assert state_of(hass, "event", "notices").attributes["replayed"] is True
    assert fake_sparky.state.bans == {}


async def test_ask_on_phone_bans_when_the_button_is_pressed(
    hass: HomeAssistant, fake_sparky: FakeSparky, init_integration: MockConfigEntry
) -> None:
    """The phone gets a button; pressing it bans and reports the result."""
    calls: list[ServiceCall] = async_mock_service(hass, "notify", "mobile_app_phone")
    await _automation(
        hass,
        "ask_on_phone.yaml",
        {
            "notices": entity_id(hass, "event", "notices"),
            "notify_service": "notify.mobile_app_phone",
        },
    )
    notice = fake_sparky.state.add_notice(kind="anomaly", address="203.0.113.7")
    await fake_sparky.state.send_notice(notice)
    await wait_for(lambda: len(calls) == 1)

    [button] = calls[0].data["data"]["actions"]
    assert button["title"] == "Ban for 4 hours"
    # Only a random token: no address, and not the context id from the logbook.
    assert re.fullmatch(r"SPARKY_BAN_\d{35}", button["action"])
    assert calls[0].context.id not in button["action"]
    assert calls[0].data["message"] == notice["message"]
    assert fake_sparky.state.bans == {}

    # Another button does nothing. The run still waits, so do not settle here.
    hass.bus.async_fire("mobile_app_notification_action", {"action": "SOMETHING_ELSE"})
    for _ in range(1000):
        await asyncio.sleep(0)
    assert fake_sparky.state.bans == {}
    assert len(calls) == 1

    hass.bus.async_fire("mobile_app_notification_action", {"action": button["action"]})
    await wait_for(lambda: len(calls) == 2)
    assert set(fake_sparky.state.bans) == {"203.0.113.7"}
    assert "203.0.113.7" in calls[1].data["message"]
    assert "Banned" in calls[1].data["message"]


async def test_ask_on_phone_reports_a_refusal(
    hass: HomeAssistant, fake_sparky: FakeSparky, init_integration: MockConfigEntry
) -> None:
    """When Sparky refuses, the phone hears that nothing was banned."""
    calls: list[ServiceCall] = async_mock_service(hass, "notify", "mobile_app_phone")
    await _automation(
        hass,
        "ask_on_phone.yaml",
        {
            "notices": entity_id(hass, "event", "notices"),
            "notify_service": "notify.mobile_app_phone",
        },
    )
    fake_sparky.state.fail("/api/v1/bans", 409, "refused", reason="own_network")
    notice = fake_sparky.state.add_notice(kind="anomaly", address="203.0.113.8")
    await fake_sparky.state.send_notice(notice)
    await wait_for(lambda: len(calls) == 1)
    [button] = calls[0].data["data"]["actions"]
    hass.bus.async_fire("mobile_app_notification_action", {"action": button["action"]})
    await wait_for(lambda: len(calls) == 2)
    assert "did not ban 203.0.113.8" in calls[1].data["message"]
