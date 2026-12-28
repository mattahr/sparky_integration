"""A small client for Sparky's /api/v1.

Every request carries the key as `Authorization: Bearer`, and every POST also
carries `X-Sparky: 1`. With an IPv4 address the connection is pinned to the
certificate fingerprint that the owner confirmed. With a name, the system's
root certificates verify Sparky's certificate as usual.

The key never appears in an exception, in a log line or in a repr.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Mapping
import contextlib
import datetime as dt
from email.utils import parsedate_to_datetime
import hashlib
import ipaddress
import math
import ssl
from typing import Any

import aiohttp
from homeassistant.util.ssl import get_default_no_verify_context
from yarl import URL

from .const import DEFAULT_PORT, DEFAULT_TITLE

REQUEST_TIMEOUT = 15.0
# A reload checks the protection before it answers.
RELOAD_TIMEOUT = 120.0
# Sparky sends a comment on the stream every 15 seconds.
STREAM_READ_TIMEOUT = 45.0
DEFAULT_RETRY_AFTER = 60.0
MAX_RETRY_AFTER = 3600.0
MAX_MESSAGE = 300

_BLOCKED_CODES = frozenset(
    {"api_key_disabled", "api_key_wrong_address", "api_key_paused"}
)


class SparkyError(Exception):
    """An error from Sparky, or on the way to it."""

    def __init__(
        self,
        message: str,
        *,
        status: int | None = None,
        code: str = "error",
        reason: str | None = None,
    ) -> None:
        """Keep the parts of the contract's error body."""
        super().__init__(message)
        self.message = message
        self.status = status
        self.code = code
        self.reason = reason


class SparkyAuthError(SparkyError):
    """401: no key, an unknown key or a revoked key."""


class SparkyKeyBlocked(SparkyError):
    """403: the key is switched off, used from a wrong address, or paused."""


class SparkyLevelError(SparkyError):
    """403 `level`: the key may only read."""


class SparkyRefused(SparkyError):
    """409 `refused`: Sparky will not ban the address; `reason` says why."""


class SparkyRateLimited(SparkyError):
    """429: too many requests or too many bans; wait `retry_after` seconds."""

    def __init__(self, message: str, *, retry_after: float, **kwargs: Any) -> None:
        """Keep how long to wait."""
        super().__init__(message, **kwargs)
        self.retry_after = retry_after


class SparkyUnavailable(SparkyError):
    """503: safe mode is on, or CrowdSec or the database does not answer."""


class SparkyConnectionError(SparkyError):
    """Sparky could not be reached, or did not answer in time."""


class SparkyCertificateError(SparkyError):
    """The certificate does not match the fingerprint, or does not verify."""


class HttpsRequiredError(ValueError):
    """The address uses http, and Sparky's API only answers over https."""


def normalize_url(url: str) -> str:
    """Return `https://host:port`, or raise ValueError.

    A trailing slash is removed and a missing port becomes 443. http, a path,
    a query, a fragment, a user name and IPv6 addresses are refused.
    """
    text = url.strip()
    if "://" not in text:
        text = f"https://{text}"
    try:
        parsed = URL(text)
        port = parsed.explicit_port
    except ValueError as err:
        raise ValueError("The address is not valid") from err
    scheme = parsed.scheme.lower()
    if scheme == "http":
        raise HttpsRequiredError("Sparky's API only answers over https")
    if scheme != "https":
        raise ValueError("The address must start with https://")
    if parsed.user is not None or parsed.password is not None:
        raise ValueError("The address may not contain a user name")
    if parsed.path not in ("", "/") or parsed.query_string or parsed.fragment:
        raise ValueError("The address may not contain a path")
    host = (parsed.raw_host or "").lower()
    if not host:
        raise ValueError("The address has no host")
    try:
        version = ipaddress.ip_address(host).version
    except ValueError:
        version = None
    if version == 6:
        raise ValueError("Sparky only listens on IPv4")
    port = port or DEFAULT_PORT
    if not 0 < port < 65536:
        raise ValueError("The port is not valid")
    return f"https://{host}:{port}"


def is_ip_url(url: str) -> bool:
    """Return True when the address has an IPv4 address instead of a name."""
    try:
        ipaddress.IPv4Address(URL(url).raw_host or "")
    except ValueError:
        return False
    return True


def sparky_id(key_info: Mapping[str, Any]) -> str | None:
    """Return Sparky's id from the answer to /api/v1/key.

    Anything but a non-empty string, including a missing id, gives None.
    """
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


def format_fingerprint(digest: bytes) -> str:
    """Format a digest as colon-separated upper-case hex, as browsers do."""
    return ":".join(f"{byte:02X}" for byte in digest)


def _parse_fingerprint(fingerprint: str | None) -> bytes | None:
    if not fingerprint:
        return None
    try:
        digest = bytes.fromhex(fingerprint.replace(":", "").strip())
    except ValueError:
        return None
    return digest if len(digest) == hashlib.sha256().digest_size else None


async def fetch_certificate_sha256(url: str) -> str:
    """Return the SHA-256 fingerprint of the certificate that Sparky presents.

    Only the TLS handshake takes place: no request is sent, so the key cannot
    leave Home Assistant before the owner has confirmed the fingerprint.
    """
    parsed = URL(url)
    try:
        async with asyncio.timeout(REQUEST_TIMEOUT):
            _, writer = await asyncio.open_connection(
                parsed.raw_host, parsed.port, ssl=get_default_no_verify_context()
            )
    except (OSError, ssl.SSLError, TimeoutError) as err:
        raise SparkyConnectionError(f"Cannot read Sparky's certificate: {err}") from err
    try:
        ssl_object = writer.get_extra_info("ssl_object")
        der = ssl_object.getpeercert(binary_form=True) if ssl_object else None
    finally:
        writer.close()
        with contextlib.suppress(OSError, ssl.SSLError, TimeoutError):
            async with asyncio.timeout(2):
                await writer.wait_closed()
    if not der:
        raise SparkyCertificateError("Sparky did not present a certificate")
    return format_fingerprint(hashlib.sha256(der).digest())


def _retry_after(value: str | None) -> float:
    if not value:
        return DEFAULT_RETRY_AFTER
    try:
        seconds = float(value)
    except ValueError:
        try:
            when = parsedate_to_datetime(value)
        except TypeError, ValueError:
            return DEFAULT_RETRY_AFTER
        if when.tzinfo is None:
            when = when.replace(tzinfo=dt.UTC)
        seconds = (when - dt.datetime.now(dt.UTC)).total_seconds()
    if not math.isfinite(seconds):
        return DEFAULT_RETRY_AFTER
    return min(max(seconds, 1.0), MAX_RETRY_AFTER)


def _as_dict(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise SparkyError("Sparky's answer is not an object", code="invalid_response")
    return value


class SparkyClient:
    """The calls of the /api/v1 contract that the integration uses."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        url: str,
        key: str,
        fingerprint: str | None,
    ) -> None:
        """Bind the client to one Sparky and one key."""
        self._session = session
        self._url = url
        self._key = key
        self._ssl: aiohttp.Fingerprint | bool | None = True
        if is_ip_url(url):
            digest = _parse_fingerprint(fingerprint)
            # Without a confirmed fingerprint an IP address is never contacted.
            self._ssl = aiohttp.Fingerprint(digest) if digest else None

    @property
    def url(self) -> str:
        """The address of Sparky."""
        return self._url

    async def key(self) -> dict[str, Any]:
        """Return the key itself, with its level and Sparky's id and name."""
        return _as_dict(await self._request("GET", "/api/v1/key"))

    async def summary(self) -> dict[str, Any]:
        """Return everything the sensors need, in one call."""
        return _as_dict(await self._request("GET", "/api/v1/summary"))

    async def hosts(self, period: str = "1h") -> dict[str, Any]:
        """Return one row per host."""
        return _as_dict(
            await self._request("GET", "/api/v1/hosts", params={"period": period})
        )

    async def countries(self, period: str = "1d") -> dict[str, Any]:
        """Return the requests per country."""
        return _as_dict(
            await self._request("GET", "/api/v1/countries", params={"period": period})
        )

    async def traffic(self, period: str) -> dict[str, Any]:
        """Return the traffic of a period, with its totals."""
        return _as_dict(
            await self._request("GET", "/api/v1/traffic", params={"period": period})
        )

    async def updates(self) -> dict[str, Any]:
        """Return the versions, and the age of what Sparky fetches."""
        return _as_dict(await self._request("GET", "/api/v1/updates"))

    async def notices(
        self, after: int | None, limit: int = 200
    ) -> list[dict[str, Any]]:
        """Return notices in rising id order, after `after` or the latest."""
        params = {"limit": str(limit)}
        if after is not None:
            params["after"] = str(after)
        answer = _as_dict(await self._request("GET", "/api/v1/notices", params=params))
        notices = answer.get("notices")
        if not isinstance(notices, list):
            raise SparkyError("Sparky's answer has no notices", code="invalid_response")
        return [notice for notice in notices if isinstance(notice, dict)]

    async def ban(self, address: str, hours: int, reason: str | None) -> dict[str, Any]:
        """Ban an IPv4 address for a number of hours."""
        body: dict[str, Any] = {"address": address, "hours": hours}
        if reason:
            body["reason"] = reason
        return _as_dict(await self._request("POST", "/api/v1/bans", body=body))

    async def fetch(self, source: str) -> None:
        """Make Sparky fetch a source now; it answers when the fetch has begun."""
        await self._request("POST", "/api/v1/updates", body={"source": source})

    async def reload(self) -> None:
        """Reload Sparky's config, and wait until it is done."""
        await self._request("POST", "/api/v1/reload", seconds=RELOAD_TIMEOUT)

    async def events(self) -> AsyncIterator[tuple[str, str]]:
        """Yield `(event, data)` from the server-sent events; skip comments.

        The first item is `("open", "")`, as soon as Sparky has accepted the
        stream. The caller catches up on missed notices then, while the
        stream buffers what arrives meanwhile, so nothing falls in between.
        The iterator ends when Sparky closes the stream.
        """
        timeout = aiohttp.ClientTimeout(
            total=None, sock_connect=REQUEST_TIMEOUT, sock_read=STREAM_READ_TIMEOUT
        )
        try:
            async with self._open(
                "GET",
                "/api/v1/events",
                accept="text/event-stream",
                client_timeout=timeout,
            ) as response:
                yield ("open", "")
                event = "message"
                data: list[str] = []
                async for raw in response.content:
                    line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
                    if not line:
                        if data:
                            yield (event, "\n".join(data))
                        event, data = "message", []
                    elif line.startswith(":"):
                        continue
                    else:
                        name, _, value = line.partition(":")
                        value = value.removeprefix(" ")
                        if name == "event":
                            event = value
                        elif name == "data":
                            data.append(value)
        except SparkyError:
            raise
        except (aiohttp.ClientError, OSError, TimeoutError, ValueError) as err:
            raise _translate(err) from err

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, str] | None = None,
        body: dict[str, Any] | None = None,
        seconds: float = REQUEST_TIMEOUT,
    ) -> Any:
        timeout = aiohttp.ClientTimeout(total=seconds)
        try:
            async with self._open(
                method, path, params=params, body=body, client_timeout=timeout
            ) as response:
                try:
                    return await response.json(content_type=None)
                except ValueError:
                    raise SparkyError(
                        "Sparky's answer is not JSON",
                        status=response.status,
                        code="invalid_response",
                    ) from None
        except SparkyError:
            raise
        except (aiohttp.ClientError, OSError, TimeoutError) as err:
            raise _translate(err) from err

    @contextlib.asynccontextmanager
    async def _open(
        self,
        method: str,
        path: str,
        *,
        client_timeout: aiohttp.ClientTimeout,
        params: dict[str, str] | None = None,
        body: dict[str, Any] | None = None,
        accept: str = "application/json",
    ) -> AsyncIterator[aiohttp.ClientResponse]:
        if self._ssl is None:
            raise SparkyCertificateError("No confirmed fingerprint for Sparky")
        headers = {"Authorization": f"Bearer {self._key}", "Accept": accept}
        if method != "GET":
            headers["X-Sparky"] = "1"
        async with self._session.request(
            method,
            f"{self._url}{path}",
            params=params,
            json=body,
            headers=headers,
            ssl=self._ssl,
            allow_redirects=False,
            timeout=client_timeout,
        ) as response:
            if response.status >= 300:
                raise await self._error(response)
            yield response

    async def _error(self, response: aiohttp.ClientResponse) -> SparkyError:
        try:
            body = await response.json(content_type=None)
        except aiohttp.ClientError, ValueError:
            body = None
        if not isinstance(body, dict):
            body = {}
        status = response.status
        code = body.get("code")
        code = code if isinstance(code, str) else f"http_{status}"
        reason = body.get("reason")
        reason = reason if isinstance(reason, str) else None
        message = body.get("message")
        message = message if isinstance(message, str) else f"Sparky answered {status}"
        message = self._clean(message)
        if status == 401:
            return SparkyAuthError(message, status=status, code=code, reason=reason)
        if status == 403 and code in _BLOCKED_CODES:
            return SparkyKeyBlocked(message, status=status, code=code, reason=reason)
        if status == 403 and code == "level":
            return SparkyLevelError(message, status=status, code=code, reason=reason)
        if status == 409:
            return SparkyRefused(message, status=status, code=code, reason=reason)
        if status == 429:
            return SparkyRateLimited(
                message,
                retry_after=_retry_after(response.headers.get("Retry-After")),
                status=status,
                code=code,
                reason=reason,
            )
        if status == 503:
            return SparkyUnavailable(message, status=status, code=code, reason=reason)
        return SparkyError(message, status=status, code=code, reason=reason)

    def _clean(self, message: str) -> str:
        """Keep Sparky's message short and printable, and never with the key."""
        message = message.replace(self._key, "**REDACTED**")
        message = "".join(char if char.isprintable() else " " for char in message)
        return message[:MAX_MESSAGE]


def _translate(err: BaseException) -> SparkyError:
    if isinstance(err, aiohttp.ServerFingerprintMismatch):
        return SparkyCertificateError(
            "Sparky's certificate does not match the confirmed fingerprint"
        )
    if isinstance(err, aiohttp.ClientConnectorCertificateError):
        return SparkyCertificateError("Sparky's certificate could not be verified")
    if isinstance(err, TimeoutError):
        return SparkyConnectionError("Sparky did not answer in time")
    return SparkyConnectionError(f"Cannot reach Sparky: {err}")
