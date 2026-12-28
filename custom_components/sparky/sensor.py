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

from .const import PERIODS
from .coordinator import (
    SlowCoordinator,
    SlowData,
    StatisticsCoordinator,
    StatisticsData,
    SummaryCoordinator,
)
from .entity import SparkyEntity, as_bool, as_counts, as_number, as_time, dig
from .models import SparkyConfigEntry

PARALLEL_UPDATES = 0

TOP_COUNTRIES = 10

type Value = int | float | str | datetime | None


@dataclass(frozen=True, kw_only=True)
class SparkySensorDescription(SensorEntityDescription):
    """A sensor read from the summary."""

    value_fn: Callable[[dict[str, Any]], Value]
    attr_fn: Callable[[dict[str, Any]], dict[str, Any] | None] | None = None


@dataclass(frozen=True, kw_only=True)
class SparkyStatisticsSensorDescription(SensorEntityDescription):
    """A sensor read from the longer periods and the versions."""

    value_fn: Callable[[StatisticsData], Value]
    attr_fn: Callable[[StatisticsData], dict[str, Any] | None] | None = None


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


def _total(period: str, name: str) -> Callable[[StatisticsData], Value]:
    return lambda data: as_number(dig(data.traffic.get(period), "totals", name))


def _countries(answer: Any) -> list[dict[str, Any]] | None:
    rows = dig(answer, "countries")
    if not isinstance(rows, list):
        return None
    return [
        {"code": row["code"], "requests": as_number(row.get("requests"))}
        for row in rows
        if isinstance(row, dict) and isinstance(row.get("code"), str)
    ]


def _countries_count(period: str) -> Callable[[StatisticsData], Value]:
    def count(data: StatisticsData) -> Value:
        countries = _countries(data.countries.get(period))
        return len(countries) if countries is not None else None

    return count


def _top_countries(period: str) -> Callable[[StatisticsData], dict[str, Any] | None]:
    def top(data: StatisticsData) -> dict[str, Any] | None:
        countries = _countries(data.countries.get(period))
        if countries is None:
            return None
        ranked = sorted(countries, key=lambda row: row["requests"] or 0, reverse=True)
        return {"top": ranked[:TOP_COUNTRIES]}

    return top


def _period_sensors(
    period: str, name: str
) -> tuple[SparkyStatisticsSensorDescription, ...]:
    """Return the sensors for the last day, week or month."""
    counts = tuple(
        SparkyStatisticsSensorDescription(
            key=f"{key}_last_{name}",
            translation_key=f"{key}_last_{name}",
            state_class=SensorStateClass.MEASUREMENT,
            value_fn=_total(period, field),
        )
        for key, field in (
            ("requests", "requests"),
            ("stopped", "stopped"),
            ("server_errors", "server_errors"),
            ("signed_in", "signed_in"),
            ("new_bans", "bans"),
        )
    )
    return (
        *counts,
        SparkyStatisticsSensorDescription(
            key=f"response_time_p95_last_{name}",
            translation_key=f"response_time_p95_last_{name}",
            device_class=SensorDeviceClass.DURATION,
            native_unit_of_measurement=UnitOfTime.MILLISECONDS,
            suggested_display_precision=0,
            state_class=SensorStateClass.MEASUREMENT,
            value_fn=_total(period, "p95_ms"),
        ),
        SparkyStatisticsSensorDescription(
            key=f"countries_last_{name}",
            translation_key=f"countries_last_{name}",
            state_class=SensorStateClass.MEASUREMENT,
            value_fn=_countries_count(period),
            attr_fn=_top_countries(period),
        ),
    )


def _version(component: str) -> SparkyStatisticsSensorDescription:
    def version(data: StatisticsData) -> Value:
        found = dig(data.updates, "versions", component)
        return found if isinstance(found, str) else None

    return SparkyStatisticsSensorDescription(
        key=f"{component}_version",
        translation_key=f"{component}_version",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=version,
    )


def _source(source: str) -> SparkyStatisticsSensorDescription:
    def attributes(data: StatisticsData) -> dict[str, Any] | None:
        found = dig(data.updates, "sources", source)
        if not isinstance(found, dict):
            return None
        last_try = as_time(found.get("last_try"))
        return {
            "automatic": as_bool(found.get("automatic")),
            "last_try": last_try.isoformat() if last_try else None,
            "last_try_ok": as_bool(found.get("ok")),
        }

    return SparkyStatisticsSensorDescription(
        key=f"{source}_updated",
        translation_key=f"{source}_updated",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda data: as_time(dig(data.updates, "sources", source, "updated")),
        attr_fn=attributes,
    )


STATISTICS_SENSORS: tuple[SparkyStatisticsSensorDescription, ...] = (
    *(
        sensor
        for period, name in PERIODS.items()
        for sensor in _period_sensors(period, name)
    ),
    *(_version(component) for component in ("crowdsec", "authelia", "caddy")),
    *(
        _source(source)
        for source in (
            "crowdsec_rules",
            "country_database",
            "cloudflare_networks",
            "bot_list",
        )
    ),
    SparkyStatisticsSensorDescription(
        key="known_vulnerabilities",
        translation_key="known_vulnerabilities",
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda data: as_number(dig(data.updates, "vulnerabilities", "found")),
    ),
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
    entities.extend(
        SparkyStatisticsSensor(data.statistics, entry, description)
        for description in STATISTICS_SENSORS
    )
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


class SparkyStatisticsSensor(SparkyEntity[StatisticsCoordinator], SensorEntity):
    """A sensor read from the longer periods and the versions."""

    entity_description: SparkyStatisticsSensorDescription

    def __init__(
        self,
        coordinator: StatisticsCoordinator,
        entry: SparkyConfigEntry,
        description: SparkyStatisticsSensorDescription,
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
