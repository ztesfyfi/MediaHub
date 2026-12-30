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
    assert _validated_addresses([public]) == [public]
    with pytest.raises(PermissionError):
        _validated_addresses([public, private])


def test_reserved_and_link_local_addresses_are_not_global():
    for address in ("127.0.0.1", "169.254.169.254", "192.168.1.1", "100.64.0.1", "::1", "fc00::1"):
        assert not ipaddress.ip_address(address).is_global
