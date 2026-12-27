"""Small helpers shared by the entity tests."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import timedelta
from functools import partial

from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import (
    Event,
    EventStateChangedData,
    HomeAssistant,
    State,
    callback,
)
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.util import dt as dt_util
from pytest_homeassistant.common import async_fire_time_changed

from custom_components.sparky.const import DOMAIN
from custom_components.sparky.stream import STREAM_TASK

from .fake_sparky import SPARKY_ID


def entity_id(hass: HomeAssistant, platform: str, key: str) -> str:
    """Return the entity id for a key, from the entity registry."""
    registry = er.async_get(hass)
    found = registry.async_get_entity_id(platform, DOMAIN, f"{SPARKY_ID}_{key}")
    assert found is not None, f"No {platform} entity for {key}"
    return found


def state(hass: HomeAssistant, platform: str, key: str) -> State:
    """Return the state of the entity for a key."""
    found = hass.states.get(entity_id(hass, platform, key))
    assert found is not None, f"No state for {platform} {key}"
    return found


async def wait_for(predicate: Callable[[], bool], rounds: int = 200_000) -> None:
    """Run the loop until `predicate` is true.

    It counts rounds of the loop instead of seconds, so it also works while
    the clock is frozen.
    """
    for _ in range(rounds):
        if predicate():
            return
        await asyncio.sleep(0)
    raise AssertionError("The condition never became true")


async def settle(hass: HomeAssistant) -> None:
    """Run until nothing is left to do but the open stream."""
    while True:
        await hass.async_block_till_done()
        busy = [
            task
            for task in hass._background_tasks
            if not task.done() and STREAM_TASK not in task.get_name()
        ]
        if not busy:
            return
        await wait_for(partial(_all_done, busy))


def _all_done(tasks: list[asyncio.Task[object]]) -> bool:
    return all(task.done() for task in tasks)


async def advance(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, seconds: float
) -> None:
    """Move the frozen clock forward and run what became due."""
    freezer.tick(timedelta(seconds=seconds))
    async_fire_time_changed(hass)
    await settle(hass)


async def wake(hass: HomeAssistant, seconds: float) -> None:
    """Run the timers that are due within `seconds`, without a frozen clock."""
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=seconds))
    await settle(hass)


def record(hass: HomeAssistant, entity: str) -> list[State]:
    """Collect the new states of an entity from now on."""
    states: list[State] = []

    @callback
    def _changed(event: Event[EventStateChangedData]) -> None:
        if (new := event.data["new_state"]) is not None:
            states.append(new)

    async_track_state_change_event(hass, [entity], _changed)
    return states
