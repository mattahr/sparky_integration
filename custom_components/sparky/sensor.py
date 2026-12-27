"""Sensors for Sparky's figures."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import EntityCategory, UnitOfInformation, UnitOfTime
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import SlowCoordinator, SlowData, SummaryCoordinator
from .entity import SparkyEntity, as_counts, as_number, as_time, dig
from .models import SparkyConfigEntry

PARALLEL_UPDATES = 0

TOP_COUNTRIES = 10

type Value = int | float | datetime | None


@dataclass(frozen=True, kw_only=True)
class SparkySensorDescription(SensorEntityDescription):
    """A sensor read from the summary."""

    value_fn: Callable[[dict[str, Any]], Value]
    attr_fn: Callable[[dict[str, Any]], dict[str, Any] | None] | None = None


@dataclass(frozen=True, kw_only=True)
class SparkySlowSensorDescription(SensorEntityDescription):
    """A sensor read from the hosts and countries."""

    value_fn: Callable[[SlowData], Value]
    attr_fn: Callable[[SlowData], dict[str, Any] | None] | None = None


@dataclass(frozen=True, kw_only=True)
class SparkyHostSensorDescription(SensorEntityDescription):
    """A sensor for one host, read from its row in /api/v1/hosts."""

    value_fn: Callable[[dict[str, Any]], Value]


def _count(*path: str) -> Callable[[dict[str, Any]], Value]:
    return lambda data: as_number(dig(data, *path))


def _measure(key: str, *path: str, **kwargs: Any) -> SparkySensorDescription:
    return SparkySensorDescription(
        key=key,
        translation_key=key,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=_count(*path),
        **kwargs,
    )


def _by_origin(data: dict[str, Any]) -> dict[str, Any] | None:
    counts = as_counts(dig(data, "bans", "by_origin"))
    return {"by_origin": counts} if counts is not None else None


SUMMARY_SENSORS: tuple[SparkySensorDescription, ...] = (
    _measure("requests_last_hour", "last_hour", "requests"),
    _measure("stopped_last_hour", "last_hour", "stopped"),
    _measure("server_errors_last_hour", "last_hour", "server_errors"),
    _measure("signed_in_last_hour", "last_hour", "signed_in"),
    _measure(
        "response_time_p95",
        "last_hour",
        "p95_ms",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.MILLISECONDS,
        suggested_display_precision=0,
    ),
    _measure("active_bans", "bans", "active", attr_fn=_by_origin),
    _measure("certificates_expiring", "certificates", "expiring"),
    _measure("certificates_failing", "certificates", "failing"),
    SparkySensorDescription(
        key="next_certificate_expiry",
        translation_key="next_certificate_expiry",
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=lambda data: as_time(dig(data, "certificates", "next_expiry")),
    ),
    _measure("hosts_with_problems", "hosts", "with_problems"),
    _measure("unread_notices", "notices", "unread"),
    _measure("unread_critical_notices", "notices", "unread_critical"),
    SparkySensorDescription(
        key="last_backup",
        translation_key="last_backup",
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=lambda data: as_time(dig(data, "backup", "last_ok")),
    ),
    _measure(
        "disk_free",
        "disk_free_bytes",
        device_class=SensorDeviceClass.DATA_SIZE,
        native_unit_of_measurement=UnitOfInformation.BYTES,
        suggested_unit_of_measurement=UnitOfInformation.GIGABYTES,
        suggested_display_precision=1,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
)


def _countries(slow: SlowData) -> list[dict[str, Any]] | None:
    rows = dig(slow.countries, "countries")
    if not isinstance(rows, list):
        return None
    return [
        {"code": row["code"], "requests": as_number(row.get("requests"))}
        for row in rows
        if isinstance(row, dict) and isinstance(row.get("code"), str)
    ]


def _countries_count(slow: SlowData) -> Value:
    countries = _countries(slow)
    return len(countries) if countries is not None else None


def _top_countries(slow: SlowData) -> dict[str, Any] | None:
    countries = _countries(slow)
    if countries is None:
        return None
    ranked = sorted(countries, key=lambda row: row["requests"] or 0, reverse=True)
    return {"top": ranked[:TOP_COUNTRIES]}


COUNTRIES_SENSOR = SparkySlowSensorDescription(
    key="countries_last_day",
    translation_key="countries_last_day",
    state_class=SensorStateClass.MEASUREMENT,
    value_fn=_countries_count,
    attr_fn=_top_countries,
)

HOST_SENSORS: tuple[SparkyHostSensorDescription, ...] = (
    SparkyHostSensorDescription(
        key="requests",
        translation_key="host_requests",
        state_class=SensorStateClass.MEASUREMENT,
        entity_registry_enabled_default=False,
        value_fn=lambda host: as_number(host.get("requests")),
    ),
    SparkyHostSensorDescription(
        key="response_time_p95",
        translation_key="host_response_time_p95",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.MILLISECONDS,
        suggested_display_precision=0,
        state_class=SensorStateClass.MEASUREMENT,
        entity_registry_enabled_default=False,
        value_fn=lambda host: as_number(host.get("p95_ms")),
    ),
)


def host_rows(slow: SlowData | None) -> dict[int, dict[str, Any]]:
    """Return the valid rows of /api/v1/hosts by host id."""
    rows = dig(slow.hosts if slow else None, "hosts")
    if not isinstance(rows, list):
        return {}
    return {
        row["id"]: row
        for row in rows
        if isinstance(row, dict)
        and isinstance(row.get("id"), int)
        and not isinstance(row.get("id"), bool)
        and isinstance(row.get("name"), str)
    }


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SparkyConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add Sparky's sensors, and sensors for hosts as they appear."""
    data = entry.runtime_data
    entities: list[SensorEntity] = [
        SparkySummarySensor(data.summary, entry, description)
        for description in SUMMARY_SENSORS
    ]
    entities.append(SparkySlowSensor(data.slow, entry, COUNTRIES_SENSOR))
    async_add_entities(entities)

    known: set[int] = set()

    @callback
    def _add_hosts() -> None:
        rows = host_rows(data.slow.data)
        new = [host_id for host_id in rows if host_id not in known]
        known.update(new)
        async_add_entities(
            SparkyHostSensor(data.slow, entry, description, host_id, rows[host_id])
            for host_id in new
            for description in HOST_SENSORS
        )

    _add_hosts()
    entry.async_on_unload(data.slow.async_add_listener(_add_hosts))


class SparkySummarySensor(SparkyEntity[SummaryCoordinator], SensorEntity):
    """A sensor read from the summary."""

    entity_description: SparkySensorDescription

    def __init__(
        self,
        coordinator: SummaryCoordinator,
        entry: SparkyConfigEntry,
        description: SparkySensorDescription,
    ) -> None:
        """Set up the sensor."""
        super().__init__(coordinator, entry, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> Value:
        """Return the value, or None when Sparky's answer has none."""
        return self.entity_description.value_fn(self.coordinator.data)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return the extra attributes, if the sensor has any."""
        if self.entity_description.attr_fn is None:
            return None
        return self.entity_description.attr_fn(self.coordinator.data)


class SparkySlowSensor(SparkyEntity[SlowCoordinator], SensorEntity):
    """A sensor read from the hosts and countries."""

    entity_description: SparkySlowSensorDescription

    def __init__(
        self,
        coordinator: SlowCoordinator,
        entry: SparkyConfigEntry,
        description: SparkySlowSensorDescription,
    ) -> None:
        """Set up the sensor."""
        super().__init__(coordinator, entry, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> Value:
        """Return the value, or None when Sparky's answer has none."""
        return self.entity_description.value_fn(self.coordinator.data)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return the extra attributes, if the sensor has any."""
        if self.entity_description.attr_fn is None:
            return None
        return self.entity_description.attr_fn(self.coordinator.data)


class SparkyHostSensor(SparkyEntity[SlowCoordinator], SensorEntity):
    """A sensor for one host."""

    entity_description: SparkyHostSensorDescription

    def __init__(
        self,
        coordinator: SlowCoordinator,
        entry: SparkyConfigEntry,
        description: SparkyHostSensorDescription,
        host_id: int,
        row: dict[str, Any],
    ) -> None:
        """Set up the sensor for one host."""
        super().__init__(coordinator, entry, f"host_{host_id}_{description.key}")
        self.entity_description = description
        self._host_id = host_id
        self._attr_translation_placeholders = {"host": row["name"]}

    @property
    def available(self) -> bool:
        """Return False when the host is gone from Sparky."""
        return super().available and self._host_id in host_rows(self.coordinator.data)

    @property
    def native_value(self) -> Value:
        """Return the host's value."""
        row = host_rows(self.coordinator.data).get(self._host_id)
        return self.entity_description.value_fn(row) if row else None
