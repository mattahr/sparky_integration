"""The service sparky.ban_address."""

from __future__ import annotations

import ipaddress
from typing import Any

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
    callback,
)
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.service import async_register_admin_service
import probatio

from .api import SparkyError, SparkyLevelError, SparkyRateLimited, SparkyRefused
from .const import (
    ATTR_ADDRESS,
    ATTR_CONFIG_ENTRY_ID,
    ATTR_HOURS,
    ATTR_REASON,
    DEFAULT_BAN_HOURS,
    DOMAIN,
    LEVEL_READ,
    MAX_BAN_HOURS,
    MAX_BAN_REASON,
    REFUSAL_REASONS,
    SERVICE_BAN_ADDRESS,
)
from .models import SparkyConfigEntry


def _ipv4(value: Any) -> str:
    """One IPv4 address, never a network or a name."""
    try:
        return str(ipaddress.IPv4Address(str(value).strip()))
    except ValueError as err:
        raise probatio.Invalid("Not an IPv4 address") from err


def _reason(value: Any) -> str:
    """A short reason on one line."""
    text = cv.string(value)
    if not text.isprintable():
        raise probatio.Invalid("The reason may not hold control characters")
    return text


BAN_SCHEMA = probatio.Schema(
    {
        probatio.Required(ATTR_CONFIG_ENTRY_ID): cv.string,
        probatio.Required(ATTR_ADDRESS): _ipv4,
        probatio.Optional(ATTR_HOURS, default=DEFAULT_BAN_HOURS): probatio.All(
            probatio.Coerce(int), probatio.Range(min=1, max=MAX_BAN_HOURS)
        ),
        probatio.Optional(ATTR_REASON): probatio.All(
            _reason, probatio.Length(max=MAX_BAN_REASON)
        ),
    }
)


def _loaded_entry(hass: HomeAssistant, entry_id: str) -> SparkyConfigEntry:
    entry = hass.config_entries.async_get_entry(entry_id)
    if (
        entry is None
        or entry.domain != DOMAIN
        or entry.state is not ConfigEntryState.LOADED
    ):
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="not_loaded"
        )
    return entry


def _read_only() -> ServiceValidationError:
    return ServiceValidationError(
        translation_domain=DOMAIN, translation_key="read_only_key"
    )


async def _async_ban_address(call: ServiceCall) -> ServiceResponse:
    """Ban one address in Sparky."""
    entry = _loaded_entry(call.hass, call.data[ATTR_CONFIG_ENTRY_ID])
    data = entry.runtime_data
    address: str = call.data[ATTR_ADDRESS]
    if data.key_info.get("level") == LEVEL_READ:
        raise _read_only()
    try:
        result = await data.client.ban(
            address, call.data[ATTR_HOURS], call.data.get(ATTR_REASON)
        )
    except SparkyLevelError as err:
        # The level has changed since the key was read: read it again, so
        # the next call is refused here.
        await data.slow.async_request_refresh()
        raise _read_only() from err
    except SparkyRefused as err:
        reason = err.reason if err.reason in REFUSAL_REASONS else "other"
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key=f"refused_{reason}",
            translation_placeholders={"address": address},
        ) from err
    except SparkyRateLimited as err:
        if err.code != "api_bans_capped":
            raise _sparky_error(err) from err
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="bans_capped"
        ) from err
    except SparkyError as err:
        raise _sparky_error(err) from err
    until = result.get("until")
    return {
        "address": address,
        "until": until if isinstance(until, str) else None,
        "already_banned": result.get("already_banned") is True,
    }


def _sparky_error(err: SparkyError) -> HomeAssistantError:
    return HomeAssistantError(
        translation_domain=DOMAIN,
        translation_key="sparky_error",
        translation_placeholders={"error": err.message},
    )


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Register the services; only an admin, or an automation, may ban."""
    async_register_admin_service(
        hass,
        DOMAIN,
        SERVICE_BAN_ADDRESS,
        _async_ban_address,
        schema=BAN_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )
