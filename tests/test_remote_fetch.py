import asyncio
import socket

import pytest

from app.services import remote_fetch
from app.services.url_safety import UnsafeSourceUrl


def test_dns_resolution_rejects_private_addresses(monkeypatch):
    monkeypatch.setattr(
        remote_fetch.socket,
        "getaddrinfo",
        lambda *_args, **_kwargs: [
            (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("10.0.0.8", 443))
        ],
    )
    with pytest.raises(UnsafeSourceUrl, match="非公网 IP"):
        remote_fetch._public_addresses("example.com", 443)


def test_dns_resolution_rejects_mixed_public_and_private_answers(monkeypatch):
    monkeypatch.setattr(
        remote_fetch.socket,
        "getaddrinfo",
        lambda *_args, **_kwargs: [
            (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("93.184.216.34", 443)),
            (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("192.168.1.10", 443)),
        ],
    )
    with pytest.raises(UnsafeSourceUrl, match="非公网 IP"):
        remote_fetch._public_addresses("example.com", 443)


@pytest.mark.asyncio
async def test_redirect_to_nonstandard_port_is_rejected(monkeypatch):
    resolver_calls = []

    def pinned_addresses(host, port):
        resolver_calls.append((host, port))
        return [{
            "hostname": host,
            "host": "93.184.216.34",
            "port": port,
            "family": socket.AF_INET,
            "proto": socket.IPPROTO_TCP,
            "flags": socket.AI_NUMERICHOST,
        }]

    class RedirectResponse:
        status = 302
        headers = {"Location": "https://example.com:8443/private"}

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

    class FakeSession:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        def get(self, *_args, **_kwargs):
            return RedirectResponse()

    monkeypatch.setattr(remote_fetch, "_public_addresses", pinned_addresses)
    monkeypatch.setattr(remote_fetch.aiohttp, "ClientSession", FakeSession)

    with pytest.raises(UnsafeSourceUrl, match="只允许使用 80/443"):
        await remote_fetch.fetch_remote_config("https://example.com/config.json")
    assert resolver_calls == [("example.com", 443)]
