"""Small helpers shared by the entity tests."""

from __future__ import annotations

from datetime import timedelta

from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant.common import async_fire_time_changed

from custom_components.sparky.const import DOMAIN

from .fake_sparky import SPARKY_ID


def entity_id(hass: HomeAssistant, platform: str, key: str) -> str:
    """Return the entity id for a key, from the entity registry."""
    found = er.async_get(hass).async_get_entity_id(
        platform, DOMAIN, f"{SPARKY_ID}_{key}"
    )
    assert found is not None, f"No {platform} entity for {key}"
    return found


def state(hass: HomeAssistant, platform: str, key: str) -> State:
    """Return the state of the entity for a key."""
    found = hass.states.get(entity_id(hass, platform, key))
    assert found is not None, f"No state for {platform} {key}"
    return found


async def advance(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, seconds: float
) -> None:
    """Move the clock forward and run what became due."""
    freezer.tick(timedelta(seconds=seconds))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
