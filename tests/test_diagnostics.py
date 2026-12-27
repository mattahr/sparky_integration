"""Tests for Sparky's diagnostics."""

from __future__ import annotations

import json

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.diagnostics import get_diagnostics_for_config_entry
from pytest_homeassistant.typing import ClientSessionGenerator

from custom_components.sparky.const import CONF_API_KEY, CONF_FINGERPRINT, CONF_URL

from .fake_sparky import API_KEY, KEY_INFO, SUMMARY, FakeSparky


@pytest.mark.usefixtures("init_integration")
async def test_diagnostics_redacts_key_and_fingerprint(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    fake_sparky: FakeSparky,
    entry: MockConfigEntry,
) -> None:
    """The key, the fingerprint and the address beyond the scheme are gone."""
    result = await get_diagnostics_for_config_entry(hass, hass_client, entry)
    text = json.dumps(result)
    assert API_KEY not in text
    assert fake_sparky.fingerprint not in text
    assert "127.0.0.1" not in text
    assert result["entry"] == {
        CONF_URL: "https://**REDACTED**",
        CONF_API_KEY: "**REDACTED**",
        CONF_FINGERPRINT: "**REDACTED**",
    }
    assert result["summary"] == SUMMARY
    assert result["loaded"] is True
    assert result["state"] == "loaded"


async def test_diagnostics_without_a_loaded_entry(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    fake_sparky: FakeSparky,
    entry: MockConfigEntry,
) -> None:
    """After a failed setup, diagnostics still give the redacted entry."""
    fake_sparky.state.key_answer = {**KEY_INFO, "sparky": {"id": "another"}}
    entry.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_ERROR

    result = await get_diagnostics_for_config_entry(hass, hass_client, entry)
    assert API_KEY not in json.dumps(result)
    assert result["entry"][CONF_API_KEY] == "**REDACTED**"
    assert result["loaded"] is False
    assert result["state"] == "setup_error"
    assert result["summary"] is None
