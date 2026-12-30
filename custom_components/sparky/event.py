"""The Notices event entity: one event per notice from Sparky."""

from __future__ import annotations

from typing import Any

from homeassistant.components.event import EventEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN
from .coordinator import SummaryCoordinator
from .entity import SparkyEntity
from .models import SparkyConfigEntry

PARALLEL_UPDATES = 0

LEVELS = ["info", "warning", "critical"]
FIELDS = (
    "id",
    "kind",
    "subject",
    "address",
    "message",
    "at",
    "test",
    # From a later Sparky; an older one does not send them, and they are None.
    "country",
    "network_owner",
    "requests_last_hour",
    "stopped_last_hour",
)


def signal_notice(entry_id: str) -> str:
    """The dispatcher signal for a notice from the stream."""
    return f"{DOMAIN}_{entry_id}_notice"


def _plain(value: Any) -> str | int | float | bool | None:
    """Keep only plain values from Sparky in the event data."""
    if isinstance(value, str | int | float | bool) or value is None:
        return value
    return None


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SparkyConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the Notices entity."""
    async_add_entities([SparkyNoticeEvent(entry.runtime_data.summary, entry)])


class SparkyNoticeEvent(SparkyEntity[SummaryCoordinator], EventEntity):
    """Fires an event of the notice's level for every notice."""

    _attr_event_types = LEVELS
    _attr_translation_key = "notices"

    def __init__(
        self, coordinator: SummaryCoordinator, entry: SparkyConfigEntry
    ) -> None:
        """Set up the entity."""
        super().__init__(coordinator, entry, "notices")
        self._entry_id = entry.entry_id

    @property
    def available(self) -> bool:
        """Stay available: notices come from the stream, not the summary."""
        return True

    @callback
    def _handle_coordinator_update(self) -> None:
        """Ignore the summary; only a notice changes the state."""

    async def async_added_to_hass(self) -> None:
        """Listen for notices from the stream."""
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass, signal_notice(self._entry_id), self.handle_notice
            )
        )

    @callback
    def handle_notice(self, notice: dict[str, Any], replayed: bool) -> None:
        """Fire the event; `replayed` marks a notice fetched afterwards."""
        level = notice.get("level")
        event_type = level if level in LEVELS else "warning"
        data = {field: _plain(notice.get(field)) for field in FIELDS}
        data["replayed"] = replayed
        self._trigger_event(event_type, data)
        self.async_write_ha_state()
