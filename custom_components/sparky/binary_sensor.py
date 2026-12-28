"""Binary sensors for Sparky's status."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import SlowCoordinator, StatisticsCoordinator, SummaryCoordinator
from .entity import SparkyEntity, as_bool, as_number, as_time, dig
from .models import SparkyConfigEntry
from .sensor import host_rows
from .stream import signal_connection

PARALLEL_UPDATES = 0

COMPONENTS = (
    "panel",
    "edge_internal",
    "edge_external",
    "crowdsec",
    "appsec",
    "authelia",
)


@dataclass(frozen=True, kw_only=True)
class SparkyBinarySensorDescription(BinarySensorEntityDescription):
    """A binary sensor read from the summary."""

    value_fn: Callable[[dict[str, Any]], bool | None]


def _not(value: bool | None) -> bool | None:
    return None if value is None else not value


def _component(name: str) -> SparkyBinarySensorDescription:
    return SparkyBinarySensorDescription(
        key=f"component_{name}",
        translation_key=f"component_{name}",
        device_class=BinarySensorDeviceClass.RUNNING,
        value_fn=lambda data: as_bool(dig(data, "components", name, "ok")),
    )


SUMMARY_BINARY_SENSORS: tuple[SparkyBinarySensorDescription, ...] = (
    SparkyBinarySensorDescription(
        key="protection",
        translation_key="protection",
        device_class=BinarySensorDeviceClass.PROBLEM,
        value_fn=lambda data: _not(as_bool(dig(data, "protection_ok"))),
    ),
    SparkyBinarySensorDescription(
        key="internet_traffic",
        translation_key="internet_traffic",
        value_fn=lambda data: as_bool(dig(data, "internet_on")),
    ),
    *(_component(name) for name in COMPONENTS),
)

STREAM = BinarySensorEntityDescription(
    key="stream",
    translation_key="stream",
    device_class=BinarySensorDeviceClass.CONNECTIVITY,
    entity_category=EntityCategory.DIAGNOSTIC,
)

FETCH_PROBLEM = BinarySensorEntityDescription(
    key="fetch_problem",
    translation_key="fetch_problem",
    device_class=BinarySensorDeviceClass.PROBLEM,
    entity_category=EntityCategory.DIAGNOSTIC,
)

HOST_PROBLEM = BinarySensorEntityDescription(
    key="problem",
    translation_key="host_problem",
    device_class=BinarySensorDeviceClass.PROBLEM,
    entity_registry_enabled_default=False,
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SparkyConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add Sparky's binary sensors, and one per host as hosts appear."""
    data = entry.runtime_data
    entities: list[BinarySensorEntity] = [
        SparkyBinarySensor(data.summary, entry, description)
        for description in SUMMARY_BINARY_SENSORS
    ]
    entities.append(SparkyStreamSensor(data.summary, entry))
    entities.append(SparkyFetchProblem(data.statistics, entry))
    async_add_entities(entities)

    known: set[int] = set()

    @callback
    def _add_hosts() -> None:
        rows = host_rows(data.slow.data)
        new = [host_id for host_id in rows if host_id not in known]
        known.update(new)
        async_add_entities(
            SparkyHostProblem(data.slow, entry, host_id, rows[host_id])
            for host_id in new
        )

    _add_hosts()
    entry.async_on_unload(data.slow.async_add_listener(_add_hosts))


class SparkyBinarySensor(SparkyEntity[SummaryCoordinator], BinarySensorEntity):
    """A binary sensor read from the summary."""

    entity_description: SparkyBinarySensorDescription

    def __init__(
        self,
        coordinator: SummaryCoordinator,
        entry: SparkyConfigEntry,
        description: SparkyBinarySensorDescription,
    ) -> None:
        """Set up the binary sensor."""
        super().__init__(coordinator, entry, description.key)
        self.entity_description = description

    @property
    def is_on(self) -> bool | None:
        """Return the state, or None when Sparky does not know it."""
        return self.entity_description.value_fn(self.coordinator.data)


class SparkyStreamSensor(SparkyEntity[SummaryCoordinator], BinarySensorEntity):
    """On while the stream of notices from Sparky is open."""

    entity_description = STREAM

    def __init__(
        self, coordinator: SummaryCoordinator, entry: SparkyConfigEntry
    ) -> None:
        """Set up the connection sensor."""
        super().__init__(coordinator, entry, STREAM.key)
        self._entry = entry

    @property
    def available(self) -> bool:
        """Stay available: the sensor reports the stream, not the summary."""
        return True

    @property
    def is_on(self) -> bool:
        """Return True while the stream is open."""
        return self._entry.runtime_data.stream.connected

    async def async_added_to_hass(self) -> None:
        """Follow the stream's connection."""
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                signal_connection(self._entry.entry_id),
                self.async_write_ha_state,
            )
        )


class SparkyFetchProblem(SparkyEntity[StatisticsCoordinator], BinarySensorEntity):
    """On when the last fetch of something from the internet failed."""

    entity_description = FETCH_PROBLEM

    def __init__(
        self, coordinator: StatisticsCoordinator, entry: SparkyConfigEntry
    ) -> None:
        """Set up the problem sensor for the fetches."""
        super().__init__(coordinator, entry, FETCH_PROBLEM.key)

    @property
    def _failed(self) -> list[str] | None:
        """Return the names of the failed fetches, or None without an answer."""
        sources = dig(self.coordinator.data.updates, "sources")
        if not isinstance(sources, dict):
            return None
        return [name for name, row in sources.items() if dig(row, "ok") is False]

    @property
    def is_on(self) -> bool | None:
        """Return True when a fetch failed."""
        failed = self._failed
        return None if failed is None else bool(failed)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return which fetches failed."""
        failed = self._failed
        return None if failed is None else {"failed": failed}


class SparkyHostProblem(SparkyEntity[SlowCoordinator], BinarySensorEntity):
    """On when a host has had problems in the last hour."""

    entity_description = HOST_PROBLEM

    def __init__(
        self,
        coordinator: SlowCoordinator,
        entry: SparkyConfigEntry,
        host_id: int,
        row: dict[str, Any],
    ) -> None:
        """Set up the problem sensor for one host."""
        super().__init__(coordinator, entry, f"host_{host_id}_problem")
        self._host_id = host_id
        self._attr_translation_placeholders = {"host": row["name"]}

    @property
    def _problem(self) -> Any:
        row = host_rows(self.coordinator.data).get(self._host_id)
        return row.get("problem") if row else None

    @property
    def available(self) -> bool:
        """Return False when the host is gone from Sparky."""
        return super().available and self._host_id in host_rows(self.coordinator.data)

    @property
    def is_on(self) -> bool:
        """Return True when the host has a problem."""
        return isinstance(self._problem, dict)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return the counts of the problem."""
        problem = self._problem
        if not isinstance(problem, dict):
            return None
        last = as_time(problem.get("last"))
        return {
            "no_answer": as_number(problem.get("no_answer")),
            "app_errors": as_number(problem.get("app_errors")),
            "last": last.isoformat() if last else None,
        }
