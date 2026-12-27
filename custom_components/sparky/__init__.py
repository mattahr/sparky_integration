"""The Sparky integration."""

from __future__ import annotations

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import SparkyAuthError, SparkyClient, SparkyError
from .const import CONF_API_KEY, CONF_FINGERPRINT, CONF_URL
from .models import SparkyConfigEntry, SparkyData

__all__ = ["SparkyConfigEntry", "SparkyData"]


async def async_setup_entry(hass: HomeAssistant, entry: SparkyConfigEntry) -> bool:
    """Set up Sparky from a config entry."""
    client = SparkyClient(
        async_get_clientsession(hass),
        entry.data[CONF_URL],
        entry.data[CONF_API_KEY],
        entry.data.get(CONF_FINGERPRINT),
    )
    try:
        key_info = await client.key()
    except SparkyAuthError as err:
        raise ConfigEntryAuthFailed(str(err)) from err
    except SparkyError as err:
        raise ConfigEntryNotReady(str(err)) from err
    entry.runtime_data = SparkyData(client=client, key_info=key_info)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: SparkyConfigEntry) -> bool:
    """Unload a config entry."""
    return True
