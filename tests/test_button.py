"""Tests for the buttons that update and reload Sparky."""

from __future__ import annotations

from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
import pytest
from pytest_homeassistant.common import MockConfigEntry

from .fake_sparky import FakeSparky
from .helpers import entity_id, state, wake

UPDATES = "/api/v1/updates"
RELOAD = "/api/v1/reload"


@pytest.fixture
def run_stream() -> bool:
    """These tests only press buttons; the stream has its own tests."""
    return False


async def _press(hass: HomeAssistant, key: str) -> None:
    await hass.services.async_call(
        "button",
        "press",
        {"entity_id": entity_id(hass, "button", key)},
        blocking=True,
    )


@pytest.mark.usefixtures("init_integration")
async def test_fetch_asks_for_the_source_and_reads_the_result(
    hass: HomeAssistant, fake_sparky: FakeSparky
) -> None:
    """The press names the source, and the result is read a little later."""
    await _press(hass, "fetch_crowdsec_rules")
    [post] = [s for s in fake_sparky.state.calls(UPDATES) if s.method == "POST"]
    assert post.body == {"source": "crowdsec_rules"}
    assert post.headers["X-Sparky"] == "1"
    fake_sparky.state.updates["sources"]["crowdsec_rules"]["ok"] = False
    await wake(hass, 31)
    assert state(hass, "binary_sensor", "fetch_problem").state == "on"


@pytest.mark.usefixtures("init_integration")
async def test_a_fetch_that_is_off_has_no_button(hass: HomeAssistant) -> None:
    """The bot list is off in the contract's example."""
    assert state(hass, "button", "fetch_bot_list").state == STATE_UNAVAILABLE
    assert state(hass, "button", "fetch_country_database").state != STATE_UNAVAILABLE


@pytest.mark.usefixtures("init_integration")
async def test_reload(hass: HomeAssistant, fake_sparky: FakeSparky) -> None:
    """The reload is one call, and its errors are shown."""
    await _press(hass, "reload")
    assert len(fake_sparky.state.calls(RELOAD)) == 1
    for status, code, text in (
        (429, "api_actions_capped", "too often"),
        (409, "reload_failed", "Fake failure"),
        (403, "level", "may only read"),
    ):
        fake_sparky.state.fail(RELOAD, status, code, times=1)
        with pytest.raises(HomeAssistantError, match=text):
            await _press(hass, "reload")


async def test_a_key_that_only_reads_has_no_buttons(
    hass: HomeAssistant, fake_sparky: FakeSparky, entry: MockConfigEntry
) -> None:
    """With the level Read, every button is unavailable."""
    fake_sparky.state.level = "read"
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    buttons = hass.states.async_all("button")
    assert len(buttons) == 5
    assert {button.state for button in buttons} == {STATE_UNAVAILABLE}
