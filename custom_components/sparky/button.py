"""Buttons that make Sparky fetch updates and reload its config."""

from __future__ import annotations

from datetime import datetime

from homeassistant.components.button import ButtonEntity, ButtonEntityDescription
from homeassistant.const import EntityCategory
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_call_later

from .api import SparkyError, SparkyLevelError, SparkyRateLimited
from .const import DOMAIN, FETCH_RESULT_DELAY, LEVEL_READ, SOURCES
from .coordinator import StatisticsCoordinator, SummaryCoordinator
from .entity import SparkyEntity, dig
from .models import SparkyConfigEntry

# One press at a time.
PARALLEL_UPDATES = 1

RELOAD = ButtonEntityDescription(
    key="reload", translation_key="reload", entity_category=EntityCategory.CONFIG
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SparkyConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the button for a reload, and one per source."""
    data = entry.runtime_data
    async_add_entities(
        [
            SparkyReloadButton(data.summary, entry),
            *(SparkyFetchButton(data.statistics, entry, source) for source in SOURCES),
        ]
    )


def _error(err: SparkyError) -> HomeAssistantError:
    """Return Home Assistant's error for one of Sparky's."""
    if isinstance(err, SparkyLevelError):
        return ServiceValidationError(
            translation_domain=DOMAIN, translation_key="read_only_key"
        )
    if isinstance(err, SparkyRateLimited) and err.code == "api_actions_capped":
        return HomeAssistantError(
            translation_domain=DOMAIN, translation_key="actions_capped"
        )
    return HomeAssistantError(
        translation_domain=DOMAIN,
        translation_key="action_failed",
        translation_placeholders={"error": err.message},
    )


def _may_act(entry: SparkyConfigEntry) -> bool:
    """Return False while the key may only read."""
    return entry.runtime_data.key_info.get("level") != LEVEL_READ


class SparkyReloadButton(SparkyEntity[SummaryCoordinator], ButtonEntity):
    """Reload the config, like Reload on Sparky's overview."""

    entity_description = RELOAD

    def __init__(
        self, coordinator: SummaryCoordinator, entry: SparkyConfigEntry
    ) -> None:
        """Set up the button."""
        super().__init__(coordinator, entry, RELOAD.key)
        self._entry = entry

    @property
    def available(self) -> bool:
        """Return False while the key may only read."""
        return super().available and _may_act(self._entry)

    async def async_press(self) -> None:
        """Reload, and read the summary again."""
        try:
            await self.coordinator.client.reload()
        except SparkyError as err:
            raise _error(err) from err
        await self.coordinator.request_fast_refresh()


class SparkyFetchButton(SparkyEntity[StatisticsCoordinator], ButtonEntity):
    """Make Sparky fetch one source now."""

    def __init__(
        self, coordinator: StatisticsCoordinator, entry: SparkyConfigEntry, source: str
    ) -> None:
        """Set up the button for one source."""
        key = f"fetch_{source}"
        super().__init__(coordinator, entry, key)
        self.entity_description = ButtonEntityDescription(
            key=key, translation_key=key, entity_category=EntityCategory.CONFIG
        )
        self._entry = entry
        self._source = source
        self._cancel_refresh: CALLBACK_TYPE | None = None

    @property
    def available(self) -> bool:
        """Return False when the fetch is off in Sparky, or the key only reads."""
        return (
            super().available
            and _may_act(self._entry)
            and dig(self.coordinator.data.updates, "sources", self._source, "automatic")
            is True
        )

    async def async_press(self) -> None:
        """Start the fetch, and read the result when it should be done."""
        try:
            await self.coordinator.client.fetch(self._source)
        except SparkyError as err:
            raise _error(err) from err
        self._cancel()
        self._cancel_refresh = async_call_later(
            self.hass, FETCH_RESULT_DELAY, self._read_result
        )

    async def async_will_remove_from_hass(self) -> None:
        """Forget the coming refresh."""
        self._cancel()

    @callback
    def _cancel(self) -> None:
        if self._cancel_refresh is not None:
            self._cancel_refresh()
            self._cancel_refresh = None

    async def _read_result(self, _now: datetime) -> None:
        self._cancel_refresh = None
        await self.coordinator.async_request_refresh()
