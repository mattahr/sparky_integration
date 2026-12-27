"""Tests for the service sparky.ban_address."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
import probatio
import pytest
from pytest_homeassistant.common import MockConfigEntry

from custom_components.sparky.const import DOMAIN

from .fake_sparky import FakeSparky
from .helpers import settle

TRANSLATIONS = Path(__file__).parent.parent / "custom_components/sparky/translations"

# The reasons for a refusal in Sparky's contract.
REFUSAL_REASONS = [
    "private",
    "never_ban",
    "control_address",
    "cloudflare",
    "own_network",
    "sparky_address",
    "session_address",
    "admin_login",
    "seen_via_cloudflare",
    "ipv6",
]

ADDRESS = "203.0.113.5"


async def _ban(
    hass: HomeAssistant, entry: MockConfigEntry, **data: Any
) -> dict[str, Any] | None:
    return await hass.services.async_call(
        DOMAIN,
        "ban_address",
        {"config_entry_id": entry.entry_id, "address": ADDRESS, **data},
        blocking=True,
        return_response=True,
    )


def _bans(fake: FakeSparky) -> list[Any]:
    return [seen for seen in fake.state.calls("/api/v1/bans") if seen.method == "POST"]


@pytest.fixture
def run_stream() -> bool:
    """The service does not need the stream."""
    return False


@pytest.mark.usefixtures("init_integration")
async def test_ban_returns_response_and_sends_x_sparky(
    hass: HomeAssistant, fake_sparky: FakeSparky, entry: MockConfigEntry
) -> None:
    """A ban answers with the address, the end and whether it was there."""
    response = await _ban(hass, entry, hours=12, reason="Home Assistant: odd traffic")
    assert response is not None
    assert response["address"] == ADDRESS
    assert response["until"] == fake_sparky.state.bans[ADDRESS]
    assert response["already_banned"] is False

    [seen] = _bans(fake_sparky)
    assert seen.headers["X-Sparky"] == "1"
    assert seen.body == {
        "address": ADDRESS,
        "hours": 12,
        "reason": "Home Assistant: odd traffic",
    }

    again = await _ban(hass, entry)
    assert again == {**response, "already_banned": True}
    assert _bans(fake_sparky)[1].body == {"address": ADDRESS, "hours": 4}


@pytest.mark.parametrize("reason", [None, "", "   "])
@pytest.mark.usefixtures("init_integration")
async def test_empty_reason_is_no_reason(
    hass: HomeAssistant,
    fake_sparky: FakeSparky,
    entry: MockConfigEntry,
    reason: str | None,
) -> None:
    """A null or empty reason sends no reason at all."""
    await _ban(hass, entry, reason=reason)
    assert _bans(fake_sparky)[0].body == {"address": ADDRESS, "hours": 4}


@pytest.mark.usefixtures("init_integration")
async def test_ban_without_response(
    hass: HomeAssistant, fake_sparky: FakeSparky, entry: MockConfigEntry
) -> None:
    """An automation may call the service without asking for the answer."""
    await hass.services.async_call(
        DOMAIN,
        "ban_address",
        {"config_entry_id": entry.entry_id, "address": ADDRESS},
        blocking=True,
    )
    assert ADDRESS in fake_sparky.state.bans


async def test_read_key_is_refused_without_calling_sparky(
    hass: HomeAssistant, fake_sparky: FakeSparky, init_integration: MockConfigEntry
) -> None:
    """A key that may only read never sends a ban."""
    fake_sparky.state.level = "read"
    await init_integration.runtime_data.slow.async_refresh()
    with pytest.raises(ServiceValidationError) as err:
        await _ban(hass, init_integration)
    assert err.value.translation_key == "read_only_key"
    assert _bans(fake_sparky) == []


@pytest.mark.usefixtures("init_integration")
async def test_level_changed_after_setup(
    hass: HomeAssistant, fake_sparky: FakeSparky, entry: MockConfigEntry
) -> None:
    """Sparky's 403 `level` reads the key again, so the next call is refused here."""
    fake_sparky.state.level = "read"
    with pytest.raises(ServiceValidationError) as err:
        await _ban(hass, entry)
    assert err.value.translation_key == "read_only_key"
    assert len(_bans(fake_sparky)) == 1
    await settle(hass)
    assert entry.runtime_data.key_info["level"] == "read"

    with pytest.raises(ServiceValidationError) as err:
        await _ban(hass, entry)
    assert err.value.translation_key == "read_only_key"
    assert len(_bans(fake_sparky)) == 1


def test_each_refusal_reason_has_a_translation() -> None:
    """Every refusal in the contract, and an unknown one, has a text."""
    for language in ("en", "sv"):
        exceptions = json.loads((TRANSLATIONS / f"{language}.json").read_text())[
            "exceptions"
        ]
        for reason in [*REFUSAL_REASONS, "other"]:
            message = exceptions[f"refused_{reason}"]["message"]
            assert "{address}" in message, (language, reason)


@pytest.mark.parametrize(
    ("reason", "key"),
    [(reason, f"refused_{reason}") for reason in REFUSAL_REASONS]
    + [("something_new", "refused_other"), (None, "refused_other")],
)
@pytest.mark.usefixtures("init_integration")
async def test_refusal_names_the_reason(
    hass: HomeAssistant,
    fake_sparky: FakeSparky,
    entry: MockConfigEntry,
    reason: str | None,
    key: str,
) -> None:
    """A refusal from Sparky is the owner's error, with Sparky's reason."""
    fake_sparky.state.fail("/api/v1/bans", 409, "refused", reason=reason)
    with pytest.raises(ServiceValidationError) as err:
        await _ban(hass, entry)
    assert err.value.translation_key == key
    assert err.value.translation_placeholders == {"address": ADDRESS}


@pytest.mark.parametrize(
    ("status", "code", "key"),
    [
        (429, "api_bans_capped", "bans_capped"),
        (429, "rate_limited", "sparky_error"),
        (503, "unavailable", "sparky_error"),
        (403, "api_key_disabled", "sparky_error"),
    ],
)
@pytest.mark.usefixtures("init_integration")
async def test_capped_is_ha_error(
    hass: HomeAssistant,
    fake_sparky: FakeSparky,
    entry: MockConfigEntry,
    status: int,
    code: str,
    key: str,
) -> None:
    """The cap on bans, and Sparky's other errors, are not the caller's fault."""
    fake_sparky.state.fail(
        "/api/v1/bans", status, code, message="Busy", retry_after="60"
    )
    with pytest.raises(HomeAssistantError) as err:
        await _ban(hass, entry)
    assert not isinstance(err.value, ServiceValidationError)
    assert err.value.translation_key == key


@pytest.mark.parametrize(
    "data",
    [
        {"address": "2001:db8::1"},
        {"address": "203.0.113.0/24"},
        {"address": "sparky.example.org"},
        {"hours": 0},
        {"hours": 169},
        {"hours": 4.9},
        {"hours": 4.0},
        {"hours": True},
        {"hours": "4"},
        {"reason": "x" * 201},
        {"reason": "two\nlines"},
    ],
)
@pytest.mark.usefixtures("init_integration")
async def test_ipv6_is_rejected_by_schema(
    hass: HomeAssistant,
    fake_sparky: FakeSparky,
    entry: MockConfigEntry,
    data: dict[str, Any],
) -> None:
    """Only one IPv4 address, 1 to 168 hours and a short reason get through."""
    with pytest.raises(probatio.Invalid):
        await _ban(hass, entry, **data)
    assert _bans(fake_sparky) == []


async def test_entry_not_loaded(
    hass: HomeAssistant, fake_sparky: FakeSparky, init_integration: MockConfigEntry
) -> None:
    """The service is there without a loaded entry, and says so."""
    assert await hass.config_entries.async_unload(init_integration.entry_id)
    with pytest.raises(ServiceValidationError) as err:
        await _ban(hass, init_integration)
    assert err.value.translation_key == "not_loaded"
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN,
            "ban_address",
            {"config_entry_id": "missing", "address": ADDRESS},
            blocking=True,
            return_response=True,
        )
    assert err.value.translation_key == "not_loaded"
    assert _bans(fake_sparky) == []
