"""Fixtures for the Sparky tests."""

from __future__ import annotations

from collections.abc import AsyncGenerator, Generator
import contextlib
from dataclasses import dataclass
import datetime as dt
import hashlib
import ipaddress
from pathlib import Path
import socket
import ssl
from typing import Any
from unittest.mock import AsyncMock, patch

import aiohttp
from aiohttp.abc import AbstractResolver, ResolveResult
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from homeassistant.core import HomeAssistant
import pytest
from pytest_homeassistant.common import MockConfigEntry

from custom_components.sparky.const import (
    CONF_API_KEY,
    CONF_FINGERPRINT,
    CONF_URL,
    DOMAIN,
)
from custom_components.sparky.stream import NoticeStream

from .fake_sparky import API_KEY, SPARKY_ID, FakeSparky
from .helpers import wait_for

NAME = "sparky.example.org"


@dataclass
class Tls:
    """The fake's certificate, and contexts made from it outside the loop."""

    server: ssl.SSLContext
    trusting_client: ssl.SSLContext
    untrusting_client: ssl.SSLContext
    fingerprint: str


def _fingerprint(der: bytes) -> str:
    return ":".join(f"{byte:02X}" for byte in hashlib.sha256(der).digest())


@pytest.fixture(scope="session")
def tls(tmp_path_factory: pytest.TempPathFactory) -> Tls:
    """Make a self-signed certificate for 127.0.0.1 and sparky.example.org."""
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Sparky test")])
    now = dt.datetime.now(dt.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(days=1))
        .not_valid_after(now + dt.timedelta(days=30))
        .add_extension(
            x509.SubjectAlternativeName(
                [
                    x509.DNSName(NAME),
                    x509.IPAddress(ipaddress.IPv4Address("127.0.0.1")),
                ]
            ),
            critical=False,
        )
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    folder: Path = tmp_path_factory.mktemp("tls")
    cert_file = folder / "cert.pem"
    key_file = folder / "key.pem"
    cert_file.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_file.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    server = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    server.load_cert_chain(cert_file, key_file)
    trusting = ssl.create_default_context(cafile=str(cert_file))
    untrusting = ssl.create_default_context()
    return Tls(
        server,
        trusting,
        untrusting,
        _fingerprint(cert.public_bytes(serialization.Encoding.DER)),
    )


@pytest.fixture
async def fake_sparky(socket_enabled: None, tls: Tls) -> AsyncGenerator[FakeSparky]:
    """Run a fake Sparky; it gives `url` (IP form), `fingerprint` and `state`."""
    fake = FakeSparky(tls.server, tls.fingerprint)
    await fake.start()
    yield fake
    await fake.stop()


class _NameResolver(AbstractResolver):
    """Resolve sparky.example.org to the fake, without DNS."""

    async def resolve(
        self, host: str, port: int = 0, family: socket.AddressFamily = socket.AF_INET
    ) -> list[ResolveResult]:
        if host != NAME:
            raise OSError(f"Unknown host {host}")
        return [
            ResolveResult(
                hostname=host,
                host="127.0.0.1",
                port=port,
                family=socket.AF_INET,
                proto=0,
                flags=socket.AI_NUMERICHOST,
            )
        ]

    async def close(self) -> None:
        return None


async def _name_session(context: ssl.SSLContext) -> aiohttp.ClientSession:
    connector = aiohttp.TCPConnector(resolver=_NameResolver(), ssl=context)
    return aiohttp.ClientSession(connector=connector)


@pytest.fixture
async def name_session(
    fake_sparky: FakeSparky, tls: Tls
) -> AsyncGenerator[aiohttp.ClientSession]:
    """A session that finds the fake by name and trusts its certificate.

    The certificate check is the stand-in: in production the system's root
    certificates verify Sparky's ACME certificate for its name.
    """
    session = await _name_session(tls.trusting_client)
    yield session
    await session.close()


@pytest.fixture
async def untrusting_name_session(
    fake_sparky: FakeSparky, tls: Tls
) -> AsyncGenerator[aiohttp.ClientSession]:
    """A session that finds the fake by name and does not trust it."""
    session = await _name_session(tls.untrusting_client)
    yield session
    await session.close()


def name_url(fake: FakeSparky) -> str:
    """The fake's address in name form."""
    return f"https://{NAME}:{fake.port}"


@pytest.fixture
def mock_setup_entry() -> Generator[AsyncMock]:
    """Keep the config flow tests from setting up the entry."""
    with patch("custom_components.sparky.async_setup_entry", return_value=True) as mock:
        yield mock


def make_entry(fake: FakeSparky, **data: Any) -> MockConfigEntry:
    """A config entry for the fake, in IP form."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="sparky.example.org",
        unique_id=SPARKY_ID,
        data={
            CONF_URL: fake.url,
            CONF_API_KEY: API_KEY,
            CONF_FINGERPRINT: fake.fingerprint,
        }
        | data,
    )


@pytest.fixture
def entry(fake_sparky: FakeSparky) -> MockConfigEntry:
    """A config entry for the fake."""
    return make_entry(fake_sparky)


@pytest.fixture
def run_stream() -> bool:
    """Whether the setup starts the stream; a test module can turn it off."""
    return True


@pytest.fixture
async def init_integration(
    hass: HomeAssistant,
    fake_sparky: FakeSparky,
    entry: MockConfigEntry,
    run_stream: bool,
) -> AsyncGenerator[MockConfigEntry]:
    """Set up the integration against the fake, and unload it afterwards.

    With the stream on, it waits until the stream is connected, so that no
    connection is half open when the test starts or ends.
    """
    entry.add_to_hass(hass)
    with contextlib.ExitStack() as stack:
        if not run_stream:
            stack.enter_context(patch.object(NoticeStream, "start", AsyncMock()))
        assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    if run_stream:
        await wait_for(lambda: entry.runtime_data.stream.connected)
    yield entry
    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
