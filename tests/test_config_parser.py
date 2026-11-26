import json

import pytest

from app.services.config_parser import preview_config


def test_parses_tvbox_plugin_sites_and_all_sections():
    config = {
        "spider": "https://example.com/spider.jar;md5;abc",
        "sites": [
            {"key": "demo", "name": "自定义爬虫", "type": 3, "api": "csp_DemoGuard",
             "searchable": 1, "quickSearch": 1, "ext": {"config": "demo"}},
            {"key": "cms", "name": "CMS", "type": 0, "api": "https://example.com/api.php"}
        ],
        "parses": [{"name": "parse", "type": 1, "url": "https://parse.example/api?url="}],
        "doh": [{"name": "Cloudflare", "url": "https://cloudflare-dns.com/dns-query"}],
        "rules": [{"name": "proxy", "hosts": ["example.com"]}],
        "lives": [{"name": "live", "url": "https://example.com/live.m3u"}],
        "headers": [{"host": "example.com", "header": {"User-Agent": "test"}}],
    }
    result = preview_config(json.dumps(config))
    assert result["detected_type"] == "tvbox_config"
    assert result["site_count"] == 2
    assert result["sites"][0]["api_kind"] == "plugin"
    assert result["sites"][0]["api"] == "csp_DemoGuard"
    assert result["sections"]["parses"]["count"] == 1
    assert result["sections"]["lives"]["count"] == 1
    assert result["spider"]["checksum_present"] is True
    assert result["executable_content_ignored"] is True


def test_rejects_oversized_config():
    with pytest.raises(ValueError):
        preview_config("x" * 1_000_001)
