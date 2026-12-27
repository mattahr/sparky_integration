"""Tests for setting up Sparky in Home Assistant."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, patch

import aiohttp
from homeassistant.config_entries import SOURCE_USER, ConfigFlowResult
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
import pytest

from custom_components.sparky.const import (
    CONF_API_KEY,
    CONF_FINGERPRINT,
    CONF_URL,
    DOMAIN,
)

from .conftest import make_entry, name_url
from .fake_sparky import API_KEY, SPARKY_ID, FakeSparky

pytestmark = pytest.mark.usefixtures("mock_setup_entry")


async def _start(hass: HomeAssistant) -> ConfigFlowResult:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    return result


async def _submit(
    hass: HomeAssistant, result: ConfigFlowResult, data: dict[str, Any]
) -> ConfigFlowResult:
    return await hass.config_entries.flow.async_configure(result["flow_id"], data)


async def test_ip_flow_confirms_fingerprint_and_creates_entry(
    hass: HomeAssistant, fake_sparky: FakeSparky
) -> None:
    """With an IP address the owner confirms the fingerprint first."""
    result = await _start(hass)
    result = await _submit(
        hass, result, {CONF_URL: fake_sparky.url + "/", CONF_API_KEY: f" {API_KEY} "}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "confirm_certificate"
    assert result["description_placeholders"]["fingerprint"] == fake_sparky.fingerprint
    # The key has not left Home Assistant before the owner confirmed.
    assert fake_sparky.state.requests == []

    result = await _submit(hass, result, {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "sparky.example.org"
    assert result["data"] == {
        CONF_URL: fake_sparky.url,
        CONF_API_KEY: API_KEY,
        CONF_FINGERPRINT: fake_sparky.fingerprint,
    }
    assert result["result"].unique_id == SPARKY_ID
    assert [seen.path for seen in fake_sparky.state.requests] == ["/api/v1/key"]


async def test_name_flow_skips_fingerprint(
    hass: HomeAssistant, fake_sparky: FakeSparky, name_session: aiohttp.ClientSession
) -> None:
    """With a name, the normal certificate check is enough."""
    fake_sparky.state.sparky_name = None
    with (
        patch(
            "custom_components.sparky.config_flow.async_get_clientsession",
            return_value=name_session,
        ),
        patch(
            "custom_components.sparky.config_flow.fetch_certificate_sha256",
            new=AsyncMock(),
        ) as fetch,
    ):
        result = await _start(hass)
        result = await _submit(
            hass,
            result,
            {CONF_URL: name_url(fake_sparky), CONF_API_KEY: API_KEY},
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Sparky"
    assert result["data"] == {
        CONF_URL: name_url(fake_sparky),
        CONF_API_KEY: API_KEY,
        CONF_FINGERPRINT: None,
    }
    fetch.assert_not_called()


async def test_bad_key_is_invalid_auth(
    hass: HomeAssistant, fake_sparky: FakeSparky
) -> None:
    """A wrong key shows an error, and the right key then works."""
    result = await _start(hass)
    result = await _submit(
        hass, result, {CONF_URL: fake_sparky.url, CONF_API_KEY: "sparky_wrong"}
    )
    result = await _submit(hass, result, {})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": "invalid_auth"}

    result = await _submit(
        hass, result, {CONF_URL: fake_sparky.url, CONF_API_KEY: API_KEY}
    )
    result = await _submit(hass, result, {})
    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.parametrize(
    "code", ["api_key_wrong_address", "api_key_disabled", "api_key_paused"]
)
async def test_blocked_key_is_key_blocked(
    hass: HomeAssistant, fake_sparky: FakeSparky, code: str
) -> None:
    """A key bound to another address, or switched off, shows its own error."""
    fake_sparky.state.fail("/api/v1/key", 403, code)
    result = await _start(hass)
    result = await _submit(
        hass, result, {CONF_URL: fake_sparky.url, CONF_API_KEY: API_KEY}
    )
    result = await _submit(hass, result, {})
    assert result["errors"] == {"base": "key_blocked"}


async def test_unreachable_is_cannot_connect(
    hass: HomeAssistant, fake_sparky: FakeSparky
) -> None:
    """When Sparky does not answer, the form says so."""
    url = fake_sparky.url
    await fake_sparky.stop()
    result = await _start(hass)
    result = await _submit(hass, result, {CONF_URL: url, CONF_API_KEY: API_KEY})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": "cannot_connect"}


async def test_certificate_changed_before_confirm(
    hass: HomeAssistant, fake_sparky: FakeSparky
) -> None:
    """A certificate that changes after it was shown is a mismatch."""
    result = await _start(hass)
    with patch(
        "custom_components.sparky.config_flow.fetch_certificate_sha256",
        return_value=":".join(["AB"] * 32),
    ):
        result = await _submit(
            hass, result, {CONF_URL: fake_sparky.url, CONF_API_KEY: API_KEY}
        )
    result = await _submit(hass, result, {})
    assert result["errors"] == {"base": "certificate_mismatch"}
    assert fake_sparky.state.requests == []


@pytest.mark.parametrize(
    ("url", "error"),
    [
        ("http://192.168.1.10:18444", "https_required"),
        ("https://sparky.example.org:18444/api", "invalid_url"),
    ],
)
async def test_http_is_refused(hass: HomeAssistant, url: str, error: str) -> None:
    """http:// and addresses with a path are refused in the form."""
    result = await _start(hass)
    result = await _submit(hass, result, {CONF_URL: url, CONF_API_KEY: API_KEY})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {CONF_URL: error}


async def test_same_sparky_aborts(hass: HomeAssistant, fake_sparky: FakeSparky) -> None:
    """The same Sparky cannot be added twice, not even on another address."""
    make_entry(fake_sparky, **{CONF_URL: "https://192.168.1.11:18444"}).add_to_hass(
        hass
    )
    result = await _start(hass)
    result = await _submit(
        hass, result, {CONF_URL: fake_sparky.url, CONF_API_KEY: API_KEY}
    )
    result = await _submit(hass, result, {})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_reauth_replaces_key(
    hass: HomeAssistant, fake_sparky: FakeSparky
) -> None:
    """A new key replaces the old one, and the URL and fingerprint stay."""
    entry = make_entry(fake_sparky, **{CONF_API_KEY: "sparky_old"})
    entry.add_to_hass(hass)
    result = await entry.start_reauth_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"

    result = await _submit(hass, result, {CONF_API_KEY: "sparky_still_wrong"})
    assert result["errors"] == {"base": "invalid_auth"}

    result = await _submit(hass, result, {CONF_API_KEY: API_KEY})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_API_KEY] == API_KEY
    assert entry.data[CONF_FINGERPRINT] == fake_sparky.fingerprint


async def test_reconfigure_same_sparky_updates_address(
    hass: HomeAssistant, fake_sparky: FakeSparky
) -> None:
    """A new address for the same Sparky is accepted after the fingerprint."""
    entry = make_entry(
        fake_sparky,
        **{CONF_URL: "https://192.168.1.11:18444", CONF_FINGERPRINT: "00:11"},
    )
    entry.add_to_hass(hass)
    result = await entry.start_reconfigure_flow(hass)
    assert result["step_id"] == "reconfigure"
    result = await _submit(hass, result, {CONF_URL: fake_sparky.url})
    assert result["step_id"] == "confirm_certificate"
    result = await _submit(hass, result, {})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data[CONF_URL] == fake_sparky.url
    assert entry.data[CONF_FINGERPRINT] == fake_sparky.fingerprint
    assert entry.data[CONF_API_KEY] == API_KEY


async def test_reconfigure_other_sparky_aborts_wrong_sparky(
    hass: HomeAssistant, fake_sparky: FakeSparky
) -> None:
    """A Sparky with another id is not accepted as a new address."""
    old_url = "https://192.168.1.11:18444"
    entry = make_entry(fake_sparky, **{CONF_URL: old_url})
    entry.add_to_hass(hass)
    fake_sparky.state.sparky_id = "0" * 32
    result = await entry.start_reconfigure_flow(hass)
    result = await _submit(hass, result, {CONF_URL: fake_sparky.url})
    result = await _submit(hass, result, {})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "wrong_sparky"
    assert entry.data[CONF_URL] == old_url
