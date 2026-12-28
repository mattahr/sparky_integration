"""The Sparky integration."""

from __future__ import annotations

from typing import Any

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.typing import ConfigType

from .api import SparkyClient
from .const import CONF_API_KEY, CONF_FINGERPRINT, CONF_URL, DOMAIN
from .coordinator import (
    DATA_AUTH,
    SlowCoordinator,
    StatisticsCoordinator,
    SummaryCoordinator,
)
from .event import signal_notice
from .models import SparkyConfigEntry, SparkyData
from .services import async_setup_services
from .stream import NoticeStream, notice_store

__all__ = ["SparkyConfigEntry", "SparkyData"]

PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.EVENT,
    Platform.SENSOR,
]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

# The kinds of `changed` that make the summary be read at once.
FAST_REFRESH_KINDS = frozenset({"status", "bans", "traffic"})


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the services, so they are there without a loaded entry."""
    async_setup_services(hass)
    return True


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
    data.statistics = StatisticsCoordinator(hass, entry, client)
    # The slow one reads the key first: it checks that this is the same Sparky.
    await data.slow.async_config_entry_first_refresh()
    await data.summary.async_config_entry_first_refresh()
    # The rest works without the statistics, so a failure here only makes their
    # sensors unavailable until the next update.
    await data.statistics.async_refresh()

    @callback
    def _notice(notice: dict[str, Any], replayed: bool) -> None:
        async_dispatcher_send(hass, signal_notice(entry.entry_id), notice, replayed)

    @callback
    def _changed(kind: str) -> None:
        if kind in FAST_REFRESH_KINDS:
            entry.async_create_task(
                hass, data.summary.request_fast_refresh(), "sparky fast refresh"
            )

    data.stream = NoticeStream(
        hass, entry, client, notice_store(hass, entry.entry_id), _notice, _changed
    )
    entry.runtime_data = data

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    await data.stream.start()
    entry.async_on_unload(data.stream.stop)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: SparkyConfigEntry) -> bool:
    """Unload a config entry.

    The stream stops first. A notice that arrived after the event entity was
    gone would otherwise be counted as seen, and be lost after the reload.
    """
    await entry.runtime_data.stream.stop()
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: SparkyConfigEntry) -> None:
    """Forget what was kept for a removed entry."""
    hass.data.get(DATA_AUTH, {}).pop(entry.entry_id, None)
    await notice_store(hass, entry.entry_id).async_remove()
