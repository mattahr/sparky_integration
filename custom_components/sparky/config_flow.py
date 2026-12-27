"""Config flow for Sparky."""

from __future__ import annotations

from collections.abc import Mapping
import logging
from typing import Any

from homeassistant.config_entries import (
    SOURCE_REAUTH,
    SOURCE_RECONFIGURE,
    ConfigFlow,
    ConfigFlowResult,
)
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)
import probatio

from .api import (
    HttpsRequiredError,
    SparkyAuthError,
    SparkyCertificateError,
    SparkyClient,
    SparkyError,
    SparkyKeyBlocked,
    fetch_certificate_sha256,
    is_ip_url,
    normalize_url,
)
from .const import CONF_API_KEY, CONF_FINGERPRINT, CONF_URL, DEFAULT_TITLE, DOMAIN

_LOGGER = logging.getLogger(__name__)

URL_FIELD = TextSelector(TextSelectorConfig(type=TextSelectorType.URL))
KEY_FIELD = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))

USER_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_URL): URL_FIELD,
        probatio.Required(CONF_API_KEY): KEY_FIELD,
    }
)
REAUTH_SCHEMA = probatio.Schema({probatio.Required(CONF_API_KEY): KEY_FIELD})
RECONFIGURE_SCHEMA = probatio.Schema({probatio.Required(CONF_URL): URL_FIELD})


def sparky_id(key_info: Mapping[str, Any]) -> str | None:
    """Return Sparky's id from the answer to /api/v1/key."""
    sparky = key_info.get("sparky")
    if isinstance(sparky, Mapping) and isinstance(sparky.get("id"), str):
        return sparky["id"] or None
    return None


def sparky_title(key_info: Mapping[str, Any]) -> str:
    """Return Sparky's name, or "Sparky" when no name is set."""
    sparky = key_info.get("sparky")
    if isinstance(sparky, Mapping) and isinstance(sparky.get("name"), str):
        return sparky["name"] or DEFAULT_TITLE
    return DEFAULT_TITLE


class SparkyConfigFlow(ConfigFlow, domain=DOMAIN):
    """Add Sparky with an address and an API key."""

    VERSION = 1
    MINOR_VERSION = 1

    def __init__(self) -> None:
        """Start without an address, key or fingerprint."""
        self._url: str | None = None
        self._key: str | None = None
        self._fingerprint: str | None = None
        self._user_input: dict[str, Any] = {}

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the address and the key."""
        errors: dict[str, str] = {}
        if user_input is not None:
            self._user_input = {CONF_URL: user_input[CONF_URL]}
            url = _parse_url(user_input[CONF_URL], errors)
            if url is not None:
                self._url = url
                self._key = user_input[CONF_API_KEY].strip()
                return await self._async_continue()
        return self._form("user", errors)

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Start asking for a new key."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for a new key; the address and fingerprint stay."""
        if user_input is not None:
            entry = self._get_reauth_entry()
            self._url = entry.data[CONF_URL]
            self._fingerprint = entry.data.get(CONF_FINGERPRINT)
            self._key = user_input[CONF_API_KEY].strip()
            return await self._async_finish()
        return self._form("reauth_confirm", {})

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for a new address of the same Sparky."""
        errors: dict[str, str] = {}
        if user_input is not None:
            self._user_input = {CONF_URL: user_input[CONF_URL]}
            url = _parse_url(user_input[CONF_URL], errors)
            if url is not None:
                self._url = url
                self._key = self._get_reconfigure_entry().data[CONF_API_KEY]
                return await self._async_continue()
        else:
            self._user_input = {CONF_URL: self._get_reconfigure_entry().data[CONF_URL]}
        return self._form("reconfigure", errors)

    async def async_step_confirm_certificate(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show the certificate's fingerprint and let the owner confirm it."""
        assert self._url is not None
        if user_input is None:
            try:
                self._fingerprint = await fetch_certificate_sha256(self._url)
            except SparkyError:
                return self._form(self._origin, {"base": "cannot_connect"})
            return self.async_show_form(
                step_id="confirm_certificate",
                data_schema=probatio.Schema({}),
                description_placeholders={
                    "url": self._url,
                    "fingerprint": self._fingerprint,
                },
            )
        return await self._async_finish()

    async def _async_continue(self) -> ConfigFlowResult:
        """Confirm the fingerprint for an IP address, else check right away."""
        assert self._url is not None
        if is_ip_url(self._url):
            return await self.async_step_confirm_certificate()
        self._fingerprint = None
        return await self._async_finish()

    async def _async_finish(self) -> ConfigFlowResult:
        """Check the key against Sparky, then create or update the entry."""
        key_info, error = await self._async_check()
        if key_info is None:
            return self._form(self._origin, {"base": error or "unknown"})
        unique_id = sparky_id(key_info)
        if unique_id is None:
            return self._form(self._origin, {"base": "cannot_connect"})
        await self.async_set_unique_id(unique_id, raise_on_progress=False)
        if self.source == SOURCE_REAUTH:
            self._abort_if_unique_id_mismatch(reason="wrong_sparky")
            return self.async_update_reload_and_abort(
                self._get_reauth_entry(), data_updates={CONF_API_KEY: self._key}
            )
        if self.source == SOURCE_RECONFIGURE:
            self._abort_if_unique_id_mismatch(reason="wrong_sparky")
            return self.async_update_reload_and_abort(
                self._get_reconfigure_entry(),
                data_updates={CONF_URL: self._url, CONF_FINGERPRINT: self._fingerprint},
            )
        self._abort_if_unique_id_configured()
        return self.async_create_entry(
            title=sparky_title(key_info),
            data={
                CONF_URL: self._url,
                CONF_API_KEY: self._key,
                CONF_FINGERPRINT: self._fingerprint,
            },
        )

    async def _async_check(self) -> tuple[dict[str, Any] | None, str | None]:
        assert self._url is not None
        assert self._key is not None
        client = SparkyClient(
            async_get_clientsession(self.hass), self._url, self._key, self._fingerprint
        )
        try:
            return await client.key(), None
        except SparkyAuthError:
            return None, "invalid_auth"
        except SparkyKeyBlocked:
            return None, "key_blocked"
        except SparkyCertificateError:
            return None, "certificate_mismatch"
        except SparkyError as err:
            _LOGGER.debug("Cannot check the key with Sparky: %s", err)
            return None, "cannot_connect"
        except Exception:
            _LOGGER.exception("Unexpected error when checking the key with Sparky")
            return None, "unknown"

    @property
    def _origin(self) -> str:
        """The step where the owner typed what is being checked."""
        if self.source == SOURCE_REAUTH:
            return "reauth_confirm"
        if self.source == SOURCE_RECONFIGURE:
            return "reconfigure"
        return "user"

    def _form(self, step_id: str, errors: dict[str, str]) -> ConfigFlowResult:
        if step_id == "reauth_confirm":
            return self.async_show_form(
                step_id=step_id,
                data_schema=REAUTH_SCHEMA,
                errors=errors,
                description_placeholders={"title": self._get_reauth_entry().title},
            )
        schema = RECONFIGURE_SCHEMA if step_id == "reconfigure" else USER_SCHEMA
        return self.async_show_form(
            step_id=step_id,
            data_schema=self.add_suggested_values_to_schema(schema, self._user_input),
            errors=errors,
        )


def _parse_url(url: str, errors: dict[str, str]) -> str | None:
    try:
        return normalize_url(url)
    except HttpsRequiredError:
        errors[CONF_URL] = "https_required"
    except ValueError:
        errors[CONF_URL] = "invalid_url"
    return None
