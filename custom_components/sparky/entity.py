"""The base entity, and readers that never trust Sparky's types."""

from __future__ import annotations

from datetime import datetime
import math
from typing import Any

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .const import CONF_URL, DOMAIN
from .coordinator import SparkyCoordinator
from .models import SparkyConfigEntry


def dig(data: Any, *path: str) -> Any:
    """Return the value at `path`, or None when a step is missing."""
    for key in path:
        if not isinstance(data, dict):
            return None
        data = data.get(key)
    return data


def as_number(value: Any) -> int | float | None:
    """Return a finite number, or None for anything else (booleans too)."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def as_bool(value: Any) -> bool | None:
    """Return a boolean, or None for anything else."""
    return value if isinstance(value, bool) else None


def as_time(value: Any) -> datetime | None:
    """Return an RFC 3339 time with a time zone, or None."""
    if not isinstance(value, str):
        return None
    try:
        parsed = dt_util.parse_datetime(value)
    except ValueError:
        return None
    if parsed is None or parsed.tzinfo is None:
        return None
    return parsed


def as_counts(value: Any) -> dict[str, int | float] | None:
    """Return a mapping of names to numbers, without anything else."""
    if not isinstance(value, dict):
        return None
    return {
        str(name): number
        for name, item in value.items()
        if (number := as_number(item)) is not None
    }


class SparkyEntity[CoordinatorT: SparkyCoordinator[Any]](
    CoordinatorEntity[CoordinatorT]
):
    """An entity of the Sparky device."""

    _attr_has_entity_name = True

    def __init__(
        self, coordinator: CoordinatorT, entry: SparkyConfigEntry, key: str
    ) -> None:
        """Name the entity after its key, and attach it to the device."""
        super().__init__(coordinator)
        assert entry.unique_id is not None
        self._attr_unique_id = f"{entry.unique_id}_{key}"
        version = dig(entry.runtime_data.summary.data, "version")
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.unique_id)},
            name=entry.title,
            manufacturer="Sparky",
            sw_version=version if isinstance(version, str) else None,
            configuration_url=entry.data[CONF_URL],
        )
