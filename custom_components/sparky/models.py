"""Runtime data for a Sparky config entry."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from homeassistant.config_entries import ConfigEntry

from .api import SparkyClient

if TYPE_CHECKING:
    from .coordinator import SlowCoordinator, StatisticsCoordinator, SummaryCoordinator
    from .stream import NoticeStream

type SparkyConfigEntry = ConfigEntry[SparkyData]


@dataclass
class SparkyData:
    """What a loaded entry keeps."""

    client: SparkyClient
    # The latest answer from /api/v1/key: the level, and Sparky's id and name.
    key_info: dict[str, Any] = field(default_factory=dict)
    summary: SummaryCoordinator = field(init=False)
    slow: SlowCoordinator = field(init=False)
    statistics: StatisticsCoordinator = field(init=False)
    stream: NoticeStream = field(init=False)
