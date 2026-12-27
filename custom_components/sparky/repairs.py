"""Repairs for a key that Sparky blocks, safe mode and a new certificate."""

from __future__ import annotations

from typing import Any

from homeassistant.components.repairs import ConfirmRepairFlow, RepairsFlow
from homeassistant.core import HomeAssistant, callback
from homeassistant.data_entry_flow import FlowResult
from homeassistant.helpers import issue_registry as ir
import probatio

from .api import (
    SparkyCertificateError,
    SparkyError,
    SparkyKeyBlocked,
    SparkyUnavailable,
    fetch_certificate_sha256,
    is_ip_url,
)
from .const import CONF_FINGERPRINT, CONF_URL, DOMAIN
from .models import SparkyConfigEntry

KEY_DISABLED = "key_disabled"
WRONG_ADDRESS = "wrong_address"
KEY_PAUSED = "key_paused"
SAFE_MODE = "safe_mode"
CERTIFICATE_CHANGED = "certificate_changed"

ISSUES = (KEY_DISABLED, WRONG_ADDRESS, KEY_PAUSED, SAFE_MODE, CERTIFICATE_CHANGED)

# The 403 codes of a key that Sparky blocks, and their repairs.
KEY_ISSUES = {
    "api_key_disabled": KEY_DISABLED,
    "api_key_wrong_address": WRONG_ADDRESS,
    "api_key_paused": KEY_PAUSED,
}


def _issue_id(entry: SparkyConfigEntry, issue: str) -> str:
    return f"{issue}_{entry.entry_id}"


@callback
def raise_issue(hass: HomeAssistant, entry: SparkyConfigEntry, issue: str) -> None:
    """Show a repair for the entry."""
    ir.async_create_issue(
        hass,
        DOMAIN,
        _issue_id(entry, issue),
        is_fixable=issue == CERTIFICATE_CHANGED,
        is_persistent=False,
        severity=ir.IssueSeverity.ERROR,
        translation_key=issue,
        translation_placeholders={"title": entry.title},
        data={"entry_id": entry.entry_id},
    )


@callback
def clear_issue(hass: HomeAssistant, entry: SparkyConfigEntry, issue: str) -> None:
    """Remove a repair of the entry, if it is there."""
    ir.async_delete_issue(hass, DOMAIN, _issue_id(entry, issue))


@callback
def report_error(
    hass: HomeAssistant, entry: SparkyConfigEntry, err: SparkyError
) -> None:
    """Show the repair that fits an error, if one does."""
    if isinstance(err, SparkyKeyBlocked) and err.code in KEY_ISSUES:
        current = KEY_ISSUES[err.code]
        for issue in KEY_ISSUES.values():
            if issue != current:
                clear_issue(hass, entry, issue)
        raise_issue(hass, entry, current)
    elif isinstance(err, SparkyUnavailable) and err.code == "safe_mode":
        raise_issue(hass, entry, SAFE_MODE)
    elif isinstance(err, SparkyCertificateError) and is_ip_url(entry.data[CONF_URL]):
        raise_issue(hass, entry, CERTIFICATE_CHANGED)


@callback
def report_success(hass: HomeAssistant, entry: SparkyConfigEntry) -> None:
    """Remove every repair: a call went through."""
    for issue in ISSUES:
        clear_issue(hass, entry, issue)


async def async_create_fix_flow(
    hass: HomeAssistant, issue_id: str, data: dict[str, Any] | None
) -> RepairsFlow:
    """Return the flow that fixes a repair."""
    if issue_id.startswith(CERTIFICATE_CHANGED) and data and "entry_id" in data:
        return CertificateChangedFlow(str(data["entry_id"]))
    return ConfirmRepairFlow()


class CertificateChangedFlow(RepairsFlow):
    """Show Sparky's new fingerprint and keep it when the owner confirms."""

    def __init__(self, entry_id: str) -> None:
        """Fix the certificate of one entry."""
        self._entry_id = entry_id
        self._fingerprint: str | None = None

    async def async_step_init(
        self, user_input: dict[str, str] | None = None
    ) -> FlowResult:
        """Start with the confirmation."""
        return await self.async_step_confirm()

    async def async_step_confirm(
        self, user_input: dict[str, str] | None = None
    ) -> FlowResult:
        """Show the fingerprint that Sparky presents now."""
        entry = self.hass.config_entries.async_get_entry(self._entry_id)
        if entry is None:
            return self.async_abort(reason="entry_removed")
        if user_input is not None and self._fingerprint is not None:
            self.hass.config_entries.async_update_entry(
                entry, data={**entry.data, CONF_FINGERPRINT: self._fingerprint}
            )
            self.hass.config_entries.async_schedule_reload(entry.entry_id)
            return self.async_create_entry(data={})
        try:
            self._fingerprint = await fetch_certificate_sha256(entry.data[CONF_URL])
        except SparkyError:
            return self.async_abort(reason="cannot_connect")
        return self.async_show_form(
            step_id="confirm",
            data_schema=probatio.Schema({}),
            description_placeholders={
                "title": entry.title,
                "url": entry.data[CONF_URL],
                "fingerprint": self._fingerprint,
            },
        )
