import json


from app.services import probe as probe_module


class FakeResponse:
    def __init__(self, data):
        self.data = data

    def get(self, key, default=None):
        return self.data.get(key, default)


def test_probe_basic_detects_json_config(monkeypatch):
    config = {"sites": [{"key": "a", "name": "A", "type": 1, "api": "https://example.com/api"}]}
    fake = {
        "status_code": 200,
        "content": json.dumps(config),
        "final_url": "https://example.com/tvbox.json",
    }

    async def fake_fetch(url):
        return fake

    monkeypatch.setattr(probe_module, "fetch_remote_config", fake_fetch)

    import asyncio
    result = asyncio.run(probe_module.probe_source("https://example.com/tvbox.json", "L1"))

    assert result["status"] == "ok"
    assert result["http_status"] == 200
    assert result["detected_format"] == "json"
    assert result["detected_type"] == "tvbox_config"
    assert result["site_count"] == 1
    assert "searchable" not in result


def test_probe_records_failure(monkeypatch):
    async def fake_fetch(url):
        raise ValueError("远程读取失败：连接超时")

    monkeypatch.setattr(probe_module, "fetch_remote_config", fake_fetch)

    import asyncio
    result = asyncio.run(probe_module.probe_source("https://example.com/bad", "L1"))

    assert result["status"] == "fail"
    assert "超时" in result["message"]
    assert result["http_status"] is None


def test_probe_deep_tvbox_sampling_detects_search(monkeypatch):
    config = {"sites": [{"key": "a", "name": "A", "type": 1, "api": "https://example.com/api"}]}
    search_result = {"list": [{"vod_id": "1", "vod_name": "测试影片"}]}

    async def fake_fetch(url):
        if "wd=test" in url:
            return {
                "status_code": 200,
                "content": json.dumps(search_result),
                "final_url": url,
            }
        return {"status_code": 200, "content": json.dumps(config), "final_url": url}

    monkeypatch.setattr(probe_module, "fetch_remote_config", fake_fetch)

    import asyncio
    result = asyncio.run(probe_module.probe_source("https://example.com/tvbox.json", "L2"))

    assert result["level"] == "L2"
    assert result["searchable"] is True


def test_probe_deep_spider_only_stays_unverified(monkeypatch):
    config = {"sites": [{"key": "s", "name": "S", "type": 3, "api": "csp_Spider", "ext": "ext"}]}

    async def fake_fetch(url):
        return {"status_code": 200, "content": json.dumps(config), "final_url": url}

    monkeypatch.setattr(probe_module, "fetch_remote_config", fake_fetch)

    import asyncio
    result = asyncio.run(probe_module.probe_source("https://example.com/tvbox.json", "L2"))

    assert result["level"] == "L2"
    # Spider 站点无法在不执行第三方代码的前提下抽样，搜索能力保持未验证。
    assert result["searchable"] is None
