"""Diagnostics for Sparky, without the key, the fingerprint or the address."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import REDACTED, async_redact_data
from homeassistant.core import HomeAssistant
from yarl import URL

from .const import CONF_API_KEY, CONF_FINGERPRINT, CONF_URL
from .models import SparkyConfigEntry

TO_REDACT = {CONF_API_KEY, CONF_FINGERPRINT}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: SparkyConfigEntry
) -> dict[str, Any]:
    """Return the entry and the latest summary."""
    data = async_redact_data(dict(entry.data), TO_REDACT)
    data[CONF_URL] = f"{URL(entry.data[CONF_URL]).scheme}://{REDACTED}"
    return {"entry": data, "summary": entry.runtime_data.summary.data}
