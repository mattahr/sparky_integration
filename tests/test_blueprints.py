"""Tests for the two blueprints."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable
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
    ("name", "inputs", "hours"),
    [
        (
            "ban_on_notice.yaml",
            {"notices", "min_level", "kinds", "hours", "reason"},
            {"hours": 4},
        ),
        (
            "ask_on_phone.yaml",
            {
                "notices",
                "notify_service",
                "min_level",
                "kinds",
                "hours_short",
                "hours_long",
                "timeout",
                "phone",
                "sparky_url",
                "without_address",
                "show_test",
            },
            {"hours_short": 1, "hours_long": 24},
        ),
    ],
)
def test_blueprints_load(name: str, inputs: set[str], hours: dict[str, int]) -> None:
    """Both blueprints load with Home Assistant's loader and call the service."""
    blueprint = _load(name)
    assert set(blueprint.inputs) == inputs
    assert blueprint.metadata["source_url"] == SOURCE.format(name=name)
    assert blueprint.inputs["min_level"]["default"] == "warning"
    for key, default in hours.items():
        assert blueprint.inputs[key]["default"] == default
    assert blueprint.inputs["kinds"]["default"] == []
    assert "sparky.ban_address" in _actions(blueprint.data["actions"])
    [trigger] = blueprint.data["triggers"]
    assert trigger["trigger"] == "event.received"


def test_ask_on_phone_defaults() -> None:
    """Test notices and notices without an address are sent; no link is set."""
    inputs = _load("ask_on_phone.yaml").inputs
    assert inputs["show_test"]["default"] is True
    assert inputs["without_address"]["default"] is True
    assert inputs["sparky_url"]["default"] == ""
    assert inputs["phone"]["default"] == "ios"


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


type Phone = Callable[..., Awaitable[list[ServiceCall]]]


@pytest.fixture
async def phone(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> AsyncGenerator[Phone]:
    """Set up ask_on_phone.yaml with inputs, and return the calls to the phone."""

    async def setup(**inputs: Any) -> list[ServiceCall]:
        calls = async_mock_service(hass, "notify", "mobile_app_phone")
        await _automation(
            hass,
            "ask_on_phone.yaml",
            {
                "notices": entity_id(hass, "event", "notices"),
                "notify_service": "notify.mobile_app_phone",
                **inputs,
            },
        )
        return calls

    yield setup
    # A run that still waits for a button would keep Home Assistant from stopping.
    await hass.services.async_call(
        "automation", "turn_off", {"entity_id": "all"}, blocking=True
    )


def _press(hass: HomeAssistant, action: str) -> None:
    hass.bus.async_fire("mobile_app_notification_action", {"action": action})


async def test_ask_on_phone_bans_when_a_button_is_pressed(
    hass: HomeAssistant, fake_sparky: FakeSparky, phone: Phone
) -> None:
    """The phone gets two buttons; pressing one bans and reports the result."""
    calls = await phone()
    notice = fake_sparky.state.add_notice(
        kind="anomaly", address="203.0.113.7", at="2026-12-27T10:30:15Z"
    )
    await fake_sparky.state.send_notice(notice)
    await wait_for(lambda: len(calls) == 1)

    data = calls[0].data["data"]
    short, long = data["actions"]
    assert short["title"] == "Ban for 1 hour"
    assert long["title"] == "Ban for 24 hours"
    for button in (short, long):
        assert button["destructive"] is True
        assert button["authenticationRequired"] is True
        # Only a random token: no address, and not the context id from the logbook.
        assert re.fullmatch(r"SPARKY_BAN_\d{35}_(SHORT|LONG)", button["action"])
        assert calls[0].context.id not in button["action"]
    assert short["action"][:-6] == long["action"][:-5] == data["tag"]
    assert calls[0].data["message"] == notice["message"]
    # The test clock is in US/Pacific: 10:30 UTC is 02:30 there.
    assert data["subtitle"] == (
        "anomaly · 203.0.113.7 · SE · Example Net"
        " · 120 requests, 14 stopped in the last hour · 02:30"
    )
    # No address to Sparky is set, so a tap opens nothing.
    assert "url" not in data
    assert "clickAction" not in data
    assert fake_sparky.state.bans == {}

    # Another button does nothing. The run still waits, so do not settle here.
    _press(hass, "SOMETHING_ELSE")
    _press(hass, data["tag"])
    for _ in range(1000):
        await asyncio.sleep(0)
    assert fake_sparky.state.bans == {}
    assert len(calls) == 1

    _press(hass, long["action"])
    await wait_for(lambda: len(calls) == 2)
    assert set(fake_sparky.state.bans) == {"203.0.113.7"}
    [ban] = [s for s in fake_sparky.state.calls("/api/v1/bans") if s.method == "POST"]
    assert ban.body["hours"] == 24
    assert "203.0.113.7" in calls[1].data["message"]
    assert "Banned" in calls[1].data["message"]
    assert calls[1].data["data"] == {"tag": data["tag"]}


async def test_ask_on_phone_first_button_and_chosen_hours(
    hass: HomeAssistant, fake_sparky: FakeSparky, phone: Phone
) -> None:
    """The first button bans for its own hours, also when they are changed."""
    calls = await phone(hours_short=2, hours_long=48)
    notice = fake_sparky.state.add_notice(kind="anomaly", address="203.0.113.7")
    await fake_sparky.state.send_notice(notice)
    await wait_for(lambda: len(calls) == 1)
    short, long = calls[0].data["data"]["actions"]
    assert short["title"] == "Ban for 2 hours"
    assert long["title"] == "Ban for 48 hours"
    _press(hass, short["action"])
    await wait_for(lambda: len(calls) == 2)
    [ban] = [s for s in fake_sparky.state.calls("/api/v1/bans") if s.method == "POST"]
    assert ban.body["hours"] == 2


async def test_ask_on_phone_leaves_out_what_an_older_sparky_does_not_send(
    hass: HomeAssistant, fake_sparky: FakeSparky, phone: Phone
) -> None:
    """Missing and empty fields leave no empty separators in the details."""
    calls = await phone()
    state = fake_sparky.state
    old = state.add_notice(kind="anomaly", address="203.0.113.7")
    for field in (
        "country",
        "network_owner",
        "requests_last_hour",
        "stopped_last_hour",
    ):
        del old[field]
    await state.send_notice(old)
    await wait_for(lambda: len(calls) == 1)
    assert re.fullmatch(
        r"anomaly · 203\.0\.113\.7 · \d\d:\d\d", calls[0].data["data"]["subtitle"]
    )
    assert len(calls[0].data["data"]["actions"]) == 2

    some = state.add_notice(
        kind="anomaly",
        address="203.0.113.8",
        country=None,
        network_owner="",
        requests_last_hour=0,
        stopped_last_hour=None,
    )
    await state.send_notice(some)
    await wait_for(lambda: len(calls) == 2)
    assert re.fullmatch(
        r"anomaly · 203\.0\.113\.8 · 0 requests in the last hour · \d\d:\d\d",
        calls[1].data["data"]["subtitle"],
    )


async def test_ask_on_phone_android_and_link(
    hass: HomeAssistant, fake_sparky: FakeSparky, phone: Phone
) -> None:
    """Android gets the details in the message; a tap opens the event log."""
    calls = await phone(phone="android", sparky_url="https://sparky.example.org/")
    notice = fake_sparky.state.add_notice(
        kind="anomaly", address="203.0.113.7", at="2026-12-27T10:30:15Z"
    )
    await fake_sparky.state.send_notice(notice)
    await wait_for(lambda: len(calls) == 1)
    data = calls[0].data["data"]
    assert calls[0].data["message"] == (
        f"{notice['message']}\n"
        "anomaly · 203.0.113.7 · SE · Example Net"
        " · 120 requests, 14 stopped in the last hour · 02:30"
    )
    assert "subtitle" not in data
    link = "https://sparky.example.org/logs/events?ip=203.0.113.7"
    assert data["url"] == link
    assert data["clickAction"] == link


async def test_ask_on_phone_sends_notices_without_an_address_without_buttons(
    hass: HomeAssistant, fake_sparky: FakeSparky, phone: Phone
) -> None:
    """No address, or the home network's own: the notice comes, nothing to press."""
    calls = await phone(sparky_url="https://sparky.example.org")
    state = fake_sparky.state
    plain = state.add_notice(
        kind="service_down",
        address=None,
        country=None,
        network_owner=None,
        requests_last_hour=None,
        stopped_last_hour=None,
    )
    home = state.add_notice(kind="api_key_wrong_address", address="192.168.1.30")
    old = state.add_notice(kind="anomaly", level="info", address="203.0.113.1")
    for notice in (plain, home, old):
        await state.send_notice(notice)
    await wait_for(lambda: len(calls) == 2)
    await settle(hass)

    assert len(calls) == 2
    assert calls[0].data["message"] == plain["message"]
    assert re.fullmatch(r"service_down · \d\d:\d\d", calls[0].data["data"]["subtitle"])
    assert "url" not in calls[0].data["data"]
    assert "actions" not in calls[0].data["data"]
    assert "actions" not in calls[1].data["data"]
    assert calls[1].data["data"]["url"].endswith("/logs/events?ip=192.168.1.30")
    # Nothing waits for a button: both runs are over.
    assert hass.states.get("automation.ask_on_phone_yaml").attributes["current"] == 0


async def test_ask_on_phone_can_skip_notices_without_an_address(
    hass: HomeAssistant, fake_sparky: FakeSparky, phone: Phone
) -> None:
    """With the choice off, only notices with an address to ban are sent."""
    calls = await phone(without_address=False)
    state = fake_sparky.state
    await state.send_notice(state.add_notice(kind="service_down", address=None))
    await state.send_notice(
        state.add_notice(kind="api_key_wrong_address", address="192.168.1.30")
    )
    await state.send_notice(state.add_notice(kind="anomaly", address="203.0.113.7"))
    await wait_for(lambda: len(calls) == 1)
    assert "203.0.113.7" in calls[0].data["data"]["subtitle"]


async def test_ask_on_phone_shows_a_test_notice_and_reports_the_refusal(
    hass: HomeAssistant, fake_sparky: FakeSparky, phone: Phone
) -> None:
    """A test notice has buttons; Sparky refuses, and the phone says it was a test."""
    calls = await phone()
    fake_sparky.state.fail("/api/v1/bans", 409, "refused", reason="own_network")
    notice = fake_sparky.state.add_notice(
        kind="anomaly", address="192.0.2.1", test=True
    )
    await fake_sparky.state.send_notice(notice)
    await wait_for(lambda: len(calls) == 1)
    data = calls[0].data["data"]
    assert data["subtitle"].startswith("Test · anomaly · 192.0.2.1 · ")
    short, _ = data["actions"]
    _press(hass, short["action"])
    await wait_for(lambda: len(calls) == 2)
    assert "did not ban 192.0.2.1" in calls[1].data["message"]
    assert "test notice" in calls[1].data["message"]
    assert fake_sparky.state.bans == {}


async def test_ask_on_phone_can_skip_test_notices_and_skips_replayed(
    hass: HomeAssistant, fake_sparky: FakeSparky, phone: Phone
) -> None:
    """With the choice off no test notice is sent; a replayed one never is."""
    calls = await phone(show_test=False)
    state = fake_sparky.state
    await state.send_notice(
        state.add_notice(kind="anomaly", address="192.0.2.1", test=True)
    )
    [entry] = hass.config_entries.async_entries("sparky")
    stream = entry.runtime_data.stream
    await settle(hass)
    await state.close_streams()
    await wait_for(lambda: not stream.connected)
    state.add_notice(kind="anomaly", address="203.0.113.6", at="2026-01-01T00:00:00Z")
    await wake(hass, 2)
    await wait_for(lambda: stream.connected)
    await settle(hass)
    assert state_of(hass, "event", "notices").attributes["replayed"] is True
    assert calls == []


async def test_ask_on_phone_reports_a_refusal(
    hass: HomeAssistant, fake_sparky: FakeSparky, phone: Phone
) -> None:
    """When Sparky refuses, the phone hears that nothing was banned."""
    calls = await phone()
    fake_sparky.state.fail("/api/v1/bans", 409, "refused", reason="own_network")
    notice = fake_sparky.state.add_notice(kind="anomaly", address="203.0.113.8")
    await fake_sparky.state.send_notice(notice)
    await wait_for(lambda: len(calls) == 1)
    short, _ = calls[0].data["data"]["actions"]
    _press(hass, short["action"])
    await wait_for(lambda: len(calls) == 2)
    assert "did not ban 203.0.113.8" in calls[1].data["message"]
    assert "test notice" not in calls[1].data["message"]
