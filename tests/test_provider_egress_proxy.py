import ipaddress

import pytest

from provider_runner.egress_proxy import (
    _allowed_host,
    _normalise_host,
    _validated_addresses,
)


def test_domain_allowlist_supports_exact_and_subdomain_rules():
    assert _allowed_host("api.example.com", ["api.example.com"])
    assert _allowed_host("cdn.example.com", ["*.example.com"])
    assert not _allowed_host("example.com", ["*.example.com"])
    assert not _allowed_host("evil-example.com", ["*.example.com"])
    assert not _allowed_host("example.net", ["example.com"])


def test_hostname_is_normalised_and_ip_literals_are_rejected():
    assert _normalise_host("API.Example.COM.") == "api.example.com"
    with pytest.raises(ValueError):
        _normalise_host("127.0.0.1")
    with pytest.raises(ValueError):
        _normalise_host("")


def test_dns_answer_must_be_entirely_public():
    public = (
        2,
        1,
        6,
        "",
        ("93.184.216.34", 443),
    )
    private = (
        2,
        1,
        6,
        "",
        ("10.0.0.8", 443),
    )
    assert _validated_addresses([public]) == [(2, 1, 6, ("93.184.216.34", 443))]
    with pytest.raises(PermissionError):
        _validated_addresses([public, private])


def test_reserved_and_link_local_addresses_are_not_global():
    for address in ("127.0.0.1", "169.254.169.254", "192.168.1.1", "100.64.0.1", "::1", "fc00::1"):
        assert not ipaddress.ip_address(address).is_global



@pytest.mark.asyncio
async def test_unlisted_http_destination_is_rejected_before_dns(monkeypatch):
    import asyncio

    from provider_runner import egress_proxy

    async def unexpected_dns(*_args, **_kwargs):
        raise AssertionError("unlisted destinations must be rejected before DNS")

    monkeypatch.setattr(egress_proxy, "_connect_public", unexpected_dns)

    async def handle(reader, writer):
        await egress_proxy._handle(reader, writer, [])

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    try:
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(
            b"GET http://example.com/video HTTP/1.1\r\n"
            b"Host: example.com\r\n\r\n"
        )
        await writer.drain()
        response = await reader.read()
        writer.close()
        await writer.wait_closed()
        assert response.startswith(b"HTTP/1.1 403 Forbidden\r\n")
    finally:
        server.close()
        await server.wait_closed()



@pytest.mark.parametrize(
    "request_bytes",
    [
        b"CONNECT example.com:443/path HTTP/1.1\r\n\r\n",
        b"CONNECT user@example.com:443 HTTP/1.1\r\n\r\n",
        b"GET http://example.com/ HTTP/1.1\r\nHost: example.com\r\nHost: example.com\r\n\r\n",
    ],
)
@pytest.mark.asyncio
async def test_ambiguous_proxy_targets_and_duplicate_host_are_rejected(monkeypatch, request_bytes):
    import asyncio

    from provider_runner import egress_proxy

    async def unexpected_connect(*_args, **_kwargs):
        raise AssertionError("malformed proxy requests must be rejected before connecting")

    monkeypatch.setattr(egress_proxy, "_connect_public", unexpected_connect)

    async def handle(reader, writer):
        await egress_proxy._handle(reader, writer, ["example.com"])

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    try:
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(request_bytes)
        await writer.drain()
        response = await reader.read()
        writer.close()
        await writer.wait_closed()
        assert response.startswith(b"HTTP/1.1 400 Bad Request\r\n")
    finally:
        server.close()
        await server.wait_closed()
