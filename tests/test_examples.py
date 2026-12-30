"""Tests for the files in examples/, with a device named Sparky."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from pathlib import Path
import re
from typing import Any

from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.helpers.template import Template
from homeassistant.setup import async_setup_component
from homeassistant.util.yaml import load_yaml
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_mock_service

from .conftest import make_entry
from .fake_sparky import FakeSparky
from .helpers import settle, wait_for

EXAMPLES = Path(__file__).parent.parent / "examples"
ENTITY = re.compile(
    r"\b(?:binary_sensor|sensor|event|button)\."
    r"sparky_[a-z0-9_]*[a-z0-9]\b"
)


def _load(name: str) -> Any:
    return load_yaml(str(EXAMPLES / name))


@pytest.fixture
async def sparky(hass: HomeAssistant, fake_sparky: FakeSparky) -> MockConfigEntry:
    """Set up a Sparky that is named Sparky."""
    made = make_entry(fake_sparky)
    entry = MockConfigEntry(
        domain=made.domain, title="Sparky", unique_id=made.unique_id, data=made.data
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await settle(hass)
    return entry


@pytest.fixture
async def automations_off(hass: HomeAssistant) -> AsyncGenerator[None]:
    """Switch the automations off afterwards, so that no timer is left."""
    yield
    await hass.services.async_call(
        "automation", "turn_off", {"entity_id": "all"}, blocking=True
    )


async def _automations(hass: HomeAssistant, name: str) -> list[ServiceCall]:
    """Set up the file's automations, and return the calls to notify."""
    calls = async_mock_service(hass, "notify", "notify")
    automations = _load(name)
    assert await async_setup_component(hass, "automation", {"automation": automations})
    await settle(hass)
    states = hass.states.async_all("automation")
    assert len(states) == len(automations)
    # An automation with an error in its configuration is unavailable.
    assert {state.state for state in states} == {"on"}
    return calls


@pytest.mark.usefixtures("sparky")
@pytest.mark.parametrize(
    "name", ["dashboard.yaml", "notifications.yaml", "automations.yaml"]
)
async def test_the_examples_name_entities_that_exist(
    hass: HomeAssistant, name: str
) -> None:
    """Each entity id in the files is one that the integration makes."""
    named = set(ENTITY.findall((EXAMPLES / name).read_text(encoding="utf-8")))
    assert named
    assert {entity for entity in named if hass.states.get(entity) is None} == set()


@pytest.mark.usefixtures("sparky")
async def test_the_dashboard_tables_have_figures(hass: HomeAssistant) -> None:
    """The markdown cards give tables without unknown figures."""
    view = _load("dashboard.yaml")
    # The file is one view, so that it can be pasted into a new view as it is.
    assert view["type"] == "sections"
    assert "views" not in view
    cards = [card for section in view["sections"] for card in section["cards"]]
    tables = [
        Template(card["content"], hass).async_render()
        for card in cards
        if card["type"] == "markdown"
    ]
    assert len(tables) == 3
    assert "| SE | 15000 |" in tables[0]
    assert "| Requests | 19500 | 19500 | 19500 |" in tables[2]
    assert "| Response time p95 | 190 ms | 190 ms | 190 ms |" in tables[2]
    assert all("unknown" not in table for table in tables)


@pytest.mark.usefixtures("sparky", "automations_off")
async def test_notifications(hass: HomeAssistant, fake_sparky: FakeSparky) -> None:
    """A critical notice is sent, and a known vulnerability."""
    calls = await _automations(hass, "notifications.yaml")
    state = fake_sparky.state
    await state.send_notice(state.add_notice(level="warning"))
    notice = state.add_notice(
        level="critical", message="The disk is full.", address=None, country=None
    )
    del notice["network_owner"]
    await state.send_notice(notice)
    await wait_for(lambda: len(calls) == 1)
    assert calls[0].data["message"] == "The disk is full."
    await state.send_notice(state.add_notice(level="critical"))
    await wait_for(lambda: len(calls) == 2)
    assert (
        calls[1].data["message"].endswith("in Authelia. (203.0.113.5, SE, Example Net)")
    )

    state.updates["vulnerabilities"]["found"] = 2
    [entry] = hass.config_entries.async_entries("sparky")
    await entry.runtime_data.statistics.async_refresh()
    await wait_for(lambda: len(calls) == 3)
    assert calls[2].data["message"].startswith("2 known vulnerabilities")


@pytest.mark.usefixtures("sparky", "automations_off")
async def test_automations_ban_and_report(
    hass: HomeAssistant, fake_sparky: FakeSparky
) -> None:
    """A password guesser is banned for a day; another notice bans nothing."""
    calls = await _automations(hass, "automations.yaml")
    state = fake_sparky.state
    await state.send_notice(state.add_notice(kind="anomaly", address="203.0.113.4"))
    await state.send_notice(
        state.add_notice(kind="guess_banned", address="203.0.113.5")
    )
    await wait_for(lambda: len(state.bans) == 1)
    await settle(hass)
    assert set(state.bans) == {"203.0.113.5"}

    await hass.services.async_call(
        "automation",
        "trigger",
        {"entity_id": "automation.sparky_weekly_report"},
        blocking=True,
    )
    await wait_for(lambda: len(calls) == 1)
    assert calls[0].data["message"] == (
        "19500 requests, 410 stopped and 14 new bans. "
        "Most requests came from SE, DE, US."
    )
