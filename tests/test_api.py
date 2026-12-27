"""Tests for the client of Sparky's /api/v1."""

from __future__ import annotations

import socket
import traceback

import aiohttp
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
import pytest

from custom_components.sparky.api import (
    HttpsRequiredError,
    SparkyAuthError,
    SparkyCertificateError,
    SparkyClient,
    SparkyConnectionError,
    SparkyError,
    SparkyKeyBlocked,
    SparkyLevelError,
    SparkyRateLimited,
    SparkyRefused,
    SparkyUnavailable,
    fetch_certificate_sha256,
    is_ip_url,
    normalize_url,
)

from .conftest import name_url
from .fake_sparky import API_KEY, SUMMARY, FakeSparky


def _client(hass: HomeAssistant, fake: FakeSparky, **kwargs: str) -> SparkyClient:
    args = {"url": fake.url, "key": API_KEY, "fingerprint": fake.fingerprint} | kwargs
    return SparkyClient(async_get_clientsession(hass), **args)


def test_normalize_url() -> None:
    """A trailing slash goes, a missing port becomes 443, http and paths fail."""
    assert (
        normalize_url("https://sparky.example.org:18444/")
        == "https://sparky.example.org:18444"
    )
    assert normalize_url("https://192.168.1.10") == "https://192.168.1.10:443"
    assert normalize_url(" HTTPS://Sparky.Example.org ") == (
        "https://sparky.example.org:443"
    )
    assert normalize_url("192.168.1.10:18444") == "https://192.168.1.10:18444"
    with pytest.raises(HttpsRequiredError):
        normalize_url("http://192.168.1.10:18444")
    assert issubclass(HttpsRequiredError, ValueError)
    for bad in (
        "https://h:1/x",
        "https://sparky.example.org:18444/api",
        "https://sparky.example.org/?a=1",
        "https://sparky.example.org/#top",
        "https://user:pass@sparky.example.org",
        "https://[2001:db8::1]:18444",
        "https://sparky.example.org:70000",
        "https://",
        "ftp://sparky.example.org",
    ):
        with pytest.raises(ValueError):
            normalize_url(bad)


def test_is_ip_url() -> None:
    """Only an IPv4 address counts as IP form."""
    assert is_ip_url("https://192.168.1.10:18444")
    assert not is_ip_url("https://sparky.example.org:18444")


ERRORS = [
    (400, "invalid", None, SparkyError),
    (401, "unauthenticated", None, SparkyAuthError),
    (403, "api_key_wrong_address", None, SparkyKeyBlocked),
    (403, "api_key_disabled", None, SparkyKeyBlocked),
    (403, "api_key_paused", None, SparkyKeyBlocked),
    (403, "level", None, SparkyLevelError),
    (409, "refused", "own_network", SparkyRefused),
    (429, "rate_limited", None, SparkyRateLimited),
    (429, "api_bans_capped", None, SparkyRateLimited),
    (503, "safe_mode", None, SparkyUnavailable),
    (503, "unavailable", None, SparkyUnavailable),
    (500, "internal", None, SparkyError),
]


@pytest.mark.parametrize(("status", "code", "reason", "cls"), ERRORS)
async def test_errors_map_to_classes(
    hass: HomeAssistant,
    fake_sparky: FakeSparky,
    status: int,
    code: str,
    reason: str | None,
    cls: type[SparkyError],
) -> None:
    """Every status and code in the contract gives its own class."""
    fake_sparky.state.fail(
        "/api/v1/summary", status, code, reason=reason, retry_after="7"
    )
    with pytest.raises(SparkyError) as caught:
        await _client(hass, fake_sparky).summary()
    err = caught.value
    assert type(err) is cls
    assert err.status == status
    assert err.code == code
    assert err.reason == reason
    assert err.message == "Fake failure"
    if cls is SparkyRateLimited:
        assert err.retry_after == 7


async def test_retry_after_defaults_when_missing(
    hass: HomeAssistant, fake_sparky: FakeSparky
) -> None:
    """A 429 without Retry-After still waits a while."""
    fake_sparky.state.fail("/api/v1/summary", 429, "rate_limited")
    with pytest.raises(SparkyRateLimited) as caught:
        await _client(hass, fake_sparky).summary()
    assert caught.value.retry_after == 60


async def test_reads_follow_the_contract(
    hass: HomeAssistant, fake_sparky: FakeSparky
) -> None:
    """Each read sends the key and the contract's parameters."""
    client = _client(hass, fake_sparky)
    assert await client.summary() == SUMMARY
    assert (await client.key())["sparky"]["name"] == "sparky.example.org"
    assert (await client.hosts())["hosts"][0]["id"] == 3
    assert (await client.countries())["countries"][0]["code"] == "SE"
    state = fake_sparky.state
    assert state.calls("/api/v1/hosts")[0].query == {"period": "1h"}
    assert state.calls("/api/v1/countries")[0].query == {"period": "1d"}
    for seen in state.requests:
        assert seen.headers["Authorization"] == f"Bearer {API_KEY}"
        assert "X-Sparky" not in seen.headers


async def test_notices_pages(hass: HomeAssistant, fake_sparky: FakeSparky) -> None:
    """Notices come in id order after the given id."""
    for _ in range(3):
        fake_sparky.state.add_notice()
    client = _client(hass, fake_sparky)
    assert [n["id"] for n in await client.notices(after=813, limit=200)] == [814, 815]
    assert [n["id"] for n in await client.notices(after=None, limit=1)] == [815]
    assert fake_sparky.state.calls("/api/v1/notices")[0].query == {
        "after": "813",
        "limit": "200",
    }


async def test_events_parse_sse(hass: HomeAssistant, fake_sparky: FakeSparky) -> None:
    """The stream yields events and skips comments."""
    client = _client(hass, fake_sparky)
    stream = client.events()
    assert await anext(stream) == ("open", "")
    await fake_sparky.state.wait_for_streams(1)
    await fake_sparky.state.send("changed", {"kind": "bans"})
    await fake_sparky.state.send("changed", "line one\nline two")
    assert await anext(stream) == ("changed", '{"kind": "bans"}')
    assert await anext(stream) == ("changed", "line one\nline two")
    await fake_sparky.state.close_streams()
    with pytest.raises(StopAsyncIteration):
        await anext(stream)
    assert fake_sparky.state.calls("/api/v1/events")[0].headers["Accept"] == (
        "text/event-stream"
    )


async def test_fetch_certificate_sha256(fake_sparky: FakeSparky) -> None:
    """The fingerprint is SHA-256 of the DER, as colon-separated hex."""
    assert await fetch_certificate_sha256(fake_sparky.url) == fake_sparky.fingerprint
    # Fetching the certificate sends nothing to Sparky, least of all the key.
    assert fake_sparky.state.requests == []


async def test_fingerprint_mismatch_is_certificate_error(
    hass: HomeAssistant, fake_sparky: FakeSparky
) -> None:
    """Another certificate than the confirmed one stops the request."""
    other = ":".join(["AB"] * 32)
    with pytest.raises(SparkyCertificateError):
        await _client(hass, fake_sparky, fingerprint=other).summary()
    assert fake_sparky.state.requests == []


async def test_untrusted_name_is_certificate_error(
    fake_sparky: FakeSparky, untrusting_name_session: aiohttp.ClientSession
) -> None:
    """With a name, a certificate the system does not trust stops the request."""
    client = SparkyClient(untrusting_name_session, name_url(fake_sparky), API_KEY, None)
    with pytest.raises(SparkyCertificateError):
        await client.summary()
    assert fake_sparky.state.requests == []


async def test_name_with_trusted_certificate_works(
    fake_sparky: FakeSparky, name_session: aiohttp.ClientSession
) -> None:
    """With a name, the normal check is used and no fingerprint is needed."""
    client = SparkyClient(name_session, name_url(fake_sparky), API_KEY, None)
    assert await client.summary() == SUMMARY


def _closed_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


async def test_connection_error(hass: HomeAssistant, socket_enabled: None) -> None:
    """A port that does not answer is a connection error."""
    client = SparkyClient(
        async_get_clientsession(hass),
        f"https://127.0.0.1:{_closed_port()}",
        API_KEY,
        ":".join(["AB"] * 32),
    )
    with pytest.raises(SparkyConnectionError):
        await client.summary()


async def test_key_is_never_in_exception_text(
    hass: HomeAssistant, fake_sparky: FakeSparky
) -> None:
    """No error carries the key, not even when Sparky echoes it."""
    errors: list[SparkyError] = []
    fake_sparky.state.fail("/api/v1/key", 401, "unauthenticated", times=1)
    fake_sparky.state.fail(
        "/api/v1/summary", 500, "internal", message=f"Bad key Bearer {API_KEY}"
    )
    client = _client(hass, fake_sparky)
    for call in (client.key, client.summary):
        try:
            await call()
        except SparkyError as err:
            errors.append(err)
    try:
        await _client(hass, fake_sparky, fingerprint=":".join(["AB"] * 32)).key()
    except SparkyError as err:
        errors.append(err)
    try:
        await SparkyClient(
            async_get_clientsession(hass),
            f"https://127.0.0.1:{_closed_port()}",
            API_KEY,
            fake_sparky.fingerprint,
        ).key()
    except SparkyError as err:
        errors.append(err)
    assert len(errors) == 4
    for err in errors:
        text = "".join(traceback.format_exception(err)) + repr(err) + str(vars(err))
        assert API_KEY not in text
    assert repr(client).count(API_KEY) == 0
