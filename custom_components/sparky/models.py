"""Runtime data for a Sparky config entry."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from homeassistant.config_entries import ConfigEntry

from .api import SparkyClient

type SparkyConfigEntry = ConfigEntry[SparkyData]


@dataclass
class SparkyData:
    """What a loaded entry keeps: the client and the answer from /api/v1/key."""

    client: SparkyClient
    key_info: dict[str, Any] = field(default_factory=dict)
