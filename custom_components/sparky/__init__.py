"""The Sparky integration."""

from __future__ import annotations

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import SparkyClient
from .const import CONF_API_KEY, CONF_FINGERPRINT, CONF_URL
from .coordinator import DATA_AUTH, SlowCoordinator, SummaryCoordinator
from .models import SparkyConfigEntry, SparkyData

__all__ = ["SparkyConfigEntry", "SparkyData"]

PLATFORMS: list[Platform] = [Platform.BINARY_SENSOR, Platform.SENSOR]


async def async_setup_entry(hass: HomeAssistant, entry: SparkyConfigEntry) -> bool:
    """Set up Sparky from a config entry."""
    client = SparkyClient(
        async_get_clientsession(hass),
        entry.data[CONF_URL],
        entry.data[CONF_API_KEY],
        entry.data.get(CONF_FINGERPRINT),
    )
    data = SparkyData(client=client)
    data.slow = SlowCoordinator(hass, entry, client, data)
    data.summary = SummaryCoordinator(hass, entry, client)
    # The slow one reads the key first: it checks that this is the same Sparky.
    await data.slow.async_config_entry_first_refresh()
    await data.summary.async_config_entry_first_refresh()
    entry.runtime_data = data

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: SparkyConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: SparkyConfigEntry) -> None:
    """Forget what was kept for a removed entry."""
    hass.data.get(DATA_AUTH, {}).pop(entry.entry_id, None)
