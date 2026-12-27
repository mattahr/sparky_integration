"""Tests for Sparky's repairs."""

from __future__ import annotations

from freezegun.api import FrozenDateTimeFactory
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.repairs import (
    process_repair_fix_flow,
    start_repair_fix_flow,
)
from pytest_homeassistant.typing import ClientSessionGenerator

from custom_components.sparky.const import CONF_FINGERPRINT, DOMAIN

from .conftest import make_entry
from .fake_sparky import FakeSparky
from .helpers import advance, settle, state, wait_for


@pytest.mark.parametrize(
    ("status", "code", "issue"),
    [
        (403, "api_key_disabled", "key_disabled"),
        (403, "api_key_wrong_address", "wrong_address"),
        (403, "api_key_paused", "key_paused"),
        (503, "safe_mode", "safe_mode"),
    ],
)
async def test_blocked_key_raises_issue_and_clears_on_success(
    hass: HomeAssistant,
    fake_sparky: FakeSparky,
    entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    init_integration: MockConfigEntry,
    issue_registry: ir.IssueRegistry,
    status: int,
    code: str,
    issue: str,
) -> None:
    """A blocked key or safe mode is a repair, not a request for a new key."""
    issue_id = f"{issue}_{entry.entry_id}"
    fake_sparky.state.fail("*", status, code)
    await fake_sparky.state.close_streams()
    await wait_for(lambda: not entry.runtime_data.stream.connected)
    await advance(hass, freezer, 1)
    await wait_for(lambda: issue_registry.async_get_issue(DOMAIN, issue_id) is not None)
    found = issue_registry.async_get_issue(DOMAIN, issue_id)
    assert found.translation_key == issue
    assert not found.is_fixable

    await advance(hass, freezer, 31)
    assert state(hass, "sensor", "requests_last_hour").state == STATE_UNAVAILABLE
    assert not list(entry.async_get_active_flows(hass, {SOURCE_REAUTH}))

    # The owner switches the key on again; the next good answer clears it.
    fake_sparky.state.clear_failures()
    await advance(hass, freezer, 300)
    await wait_for(lambda: entry.runtime_data.stream.connected)
    await settle(hass)
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None
    assert state(hass, "sensor", "requests_last_hour").state == "812"


async def test_certificate_change_raises_fixable_issue(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    fake_sparky: FakeSparky,
    issue_registry: ir.IssueRegistry,
) -> None:
    """A new certificate on an IP address gives a repair that confirms it."""
    entry = make_entry(fake_sparky, **{CONF_FINGERPRINT: ":".join(["AB"] * 32)})
    entry.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert fake_sparky.state.requests == []

    issue_id = f"certificate_changed_{entry.entry_id}"
    found = issue_registry.async_get_issue(DOMAIN, issue_id)
    assert found is not None
    assert found.is_fixable

    assert await async_setup_component(hass, "repairs", {})
    client = await hass_client()
    flow = await start_repair_fix_flow(client, DOMAIN, issue_id)
    assert flow["step_id"] == "confirm"
    assert flow["description_placeholders"]["fingerprint"] == fake_sparky.fingerprint

    result = await process_repair_fix_flow(client, flow["flow_id"])
    assert result["type"] == "create_entry"
    await settle(hass)
    assert entry.data[CONF_FINGERPRINT] == fake_sparky.fingerprint
    assert entry.state is ConfigEntryState.LOADED
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None
