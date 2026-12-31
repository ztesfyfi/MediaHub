import asyncio
import json

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app import db as db_module
from app.core.config import settings
from app.main import app
from app.services import catalog_search as catalog_module
from app.models import SiteEndpoint, SourceSiteLink

ADMIN = {"X-Admin-Token": "catalog-test-token"}


@pytest.fixture
def client(tmp_path, monkeypatch):
    from app.api import dependencies as deps

    settings.admin_token = "catalog-test-token"
    with deps._lock:
        deps._failures.clear()
    engine = create_engine(
        f"sqlite:///{tmp_path / 'catalog.db'}",
        connect_args={"check_same_thread": False},
    )
    db_module.engine = engine
    db_module.SessionLocal = sessionmaker(
        bind=engine, autoflush=False, autocommit=False, expire_on_commit=False
    )
    db_module.init_db()
    catalog_module._TVBOX_CACHE.clear()
    with TestClient(app) as test_client:
        yield test_client
    engine.dispose()


def _add_source(client, name: str, source_type: str, url: str) -> int:
    response = client.post("/api/v1/sources", headers=ADMIN, json={
        "name": name, "source_type": source_type, "url": url
    })
    assert response.status_code == 201, response.text
    return response.json()["id"]


# ---------- 播放地址解析 ----------

def test_parse_play_lines_standard():
    assert catalog_module._parse_play_lines(
        "第1集$https://a.com/1.m3u8#第2集$https://a.com/2.m3u8"
    ) == [
        {"name": "第1集", "url": "https://a.com/1.m3u8"},
        {"name": "第2集", "url": "https://a.com/2.m3u8"},
    ]


def test_parse_play_lines_plain_url():
    assert catalog_module._parse_play_lines("https://a.com/x.mp4") == [
        {"name": "正片", "url": "https://a.com/x.mp4"}
    ]


def test_parse_play_lines_dollar_in_name():
    assert catalog_module._parse_play_lines("播放组$集1$https://a.com/1.mp4") == [
        {"name": "播放组$集1", "url": "https://a.com/1.mp4"}
    ]


def test_parse_play_lines_skips_non_http():
    assert catalog_module._parse_play_lines("第1集$ftp://a.com/x.mp4") == []


# ---------- 搜索结果解析 ----------

def test_parse_results_json_apple_cms():
    payload = {"list": [{
        "vod_id": "1", "vod_name": "流浪地球2", "type_name": "电影",
        "vod_year": "2023", "vod_remarks": "HD",
        "vod_pic": "https://a.com/p.jpg", "vod_play_url": "正片$https://a.com/1.m3u8",
    }]}
    items = catalog_module._parse_results(json.dumps(payload))
    assert len(items) == 1
    item = items[0]
    assert item["title"] == "流浪地球2"
    assert item["year"] == 2023
    assert item["media_type"] == "movie"
    assert item["episodes"] == [{"name": "正片", "url": "https://a.com/1.m3u8"}]


def test_parse_results_xml_with_episodes():
    xml = (
        '<?xml version="1.0"?><rss><list><video>'
        "<id>1</id><name>测试片</name><type>电视剧</type><year>2023</year>"
        "<note>更新至10集</note>"
        "<dl><dd>第1集$https://a.com/1.m3u8</dd><dd>第2集$https://a.com/2.m3u8</dd></dl>"
        "</video></list></rss>"
    )
    items = catalog_module._parse_results(xml)
    assert len(items) == 1
    assert items[0]["title"] == "测试片"
    assert items[0]["media_type"] == "tv"
    assert [ep["name"] for ep in items[0]["episodes"]] == ["第1集", "第2集"]


# ---------- 聚合搜索 ----------

def test_catalog_search_aggregates_direct_sources(client, monkeypatch):
    _add_source(client, "源A", "cms_json", "https://a.com/api")
    _add_source(client, "源B", "cms_json", "https://b.com/api")

    async def fake_fetch(url):
        if "a.com" in url:
            return {"status_code": 200, "content": json.dumps({"list": [{
                "vod_id": "1", "vod_name": "流浪地球2", "type_name": "电影",
                "vod_play_url": "正片$https://a.com/1.m3u8",
            }]}), "final_url": url}
        if "b.com" in url:
            return {"status_code": 200, "content": json.dumps({"list": [{
                "vod_id": "2", "vod_name": "流浪地球2", "type_name": "电影",
                "vod_play_url": "正片$https://b.com/1.mp4",
            }]}), "final_url": url}
        return {"status_code": 200, "content": "{}", "final_url": url}

    monkeypatch.setattr(catalog_module, "fetch_remote_config", fake_fetch)

    result = client.get("/api/v1/catalog/search", params={"keyword": "流浪地球2"})
    assert result.status_code == 200, result.text
    data = result.json()
    assert data["site_count"] == 2
    assert data["success_count"] == 2
    assert data["result_count"] == 1
    sources = data["results"][0]["sources"]
    assert len(sources) == 2
    urls = {ep["url"] for source in sources for ep in source["episodes"]}
    assert urls == {"https://a.com/1.m3u8", "https://b.com/1.mp4"}


def test_catalog_search_isolates_failing_site(client, monkeypatch):
    _add_source(client, "好源", "cms_json", "https://good.com/api")
    _add_source(client, "坏源", "cms_json", "https://bad.com/api")

    async def fake_fetch(url):
        if "bad.com" in url:
            raise ValueError("远程读取失败：连接超时")
        return {"status_code": 200, "content": json.dumps({"list": [{
            "vod_id": "1", "vod_name": "某片", "type_name": "电影",
            "vod_play_url": "正片$https://good.com/1.m3u8",
        }]}), "final_url": url}

    monkeypatch.setattr(catalog_module, "fetch_remote_config", fake_fetch)

    result = client.get("/api/v1/catalog/search", params={"keyword": "某片"})
    data = result.json()
    assert data["success_count"] == 1
    assert data["failed_count"] == 1
    assert data["failures"][0]["source_name"] == "坏源"
    assert data["result_count"] == 1


def test_catalog_expands_tvbox_direct_sites(client, monkeypatch):
    _add_source(client, "多仓配置", "tvbox_config", "https://a.com/tvbox.json")
    config = {"sites": [
        {"key": "x", "name": "站点X", "type": 1, "api": "https://x.com/api"},
        {"key": "y", "name": "站点Y", "type": 3, "api": "csp_spider"},
        {"key": "z", "name": "站点Z", "type": 0, "api": "https://z.com/api"},
    ]}

    async def fake_fetch(url):
        if "tvbox.json" in url:
            return {"status_code": 200, "content": json.dumps(config), "final_url": url}
        return {"status_code": 200, "content": json.dumps({"list": []}), "final_url": url}

    monkeypatch.setattr(catalog_module, "fetch_remote_config", fake_fetch)

    result = client.get("/api/v1/catalog/sites")
    assert result.status_code == 200
    data = result.json()
    assert data["count"] == 2  # 跳过 spider 站点 Y
    assert {site["site_name"] for site in data["sites"]} == {"站点X", "站点Z"}


def test_catalog_merges_same_title_with_missing_year(client, monkeypatch):
    _add_source(client, "源A", "cms_json", "https://a.com/api")
    _add_source(client, "源B", "cms_json", "https://b.com/api")

    async def fake_fetch(url):
        if "a.com" in url:
            return {"status_code": 200, "content": json.dumps({"list": [{
                "vod_id": "1", "vod_name": "同名片", "type_name": "电影",
                "vod_year": "2023", "vod_play_url": "正片$https://a.com/1.m3u8",
            }]}), "final_url": url}
        return {"status_code": 200, "content": json.dumps({"list": [{
            "vod_id": "2", "vod_name": "同名片", "type_name": "电影",
            "vod_play_url": "正片$https://b.com/1.mp4",
        }]}), "final_url": url}

    monkeypatch.setattr(catalog_module, "fetch_remote_config", fake_fetch)

    data = client.get("/api/v1/catalog/search", params={"keyword": "同名片"}).json()
    assert data["result_count"] == 1
    assert data["results"][0]["year"] == 2023
    assert len(data["results"][0]["sources"]) == 2


def test_catalog_sites_empty_without_sources(client):
    result = client.get("/api/v1/catalog/sites")
    assert result.status_code == 200
    assert result.json()["count"] == 0



def test_catalog_search_prefers_healthy_endpoint_pool(client, monkeypatch):
    source_id = _add_source(client, "已提取配置", "tvbox_config", "https://config.example.com/tvbox.json")
    _add_source(client, "旧直连来源", "cms_json", "https://legacy.example.com/api")
    with db_module.SessionLocal() as db:
        endpoint = SiteEndpoint(
            identity_key="a" * 64,
            name="已验证站点",
            api="https://healthy.example.com/api",
            api_kind="url",
            site_type=1,
            searchable=True,
            quick_search=True,
            filterable=True,
            status="healthy",
        )
        db.add(endpoint)
        db.flush()
        db.add(SourceSiteLink(source_id=source_id, site_id=endpoint.id,
                              source_site_name="已验证站点"))
        db.commit()

    requested = []

    async def fake_fetch(url):
        requested.append(url)
        return {"status_code": 200, "content": json.dumps({"list": [{
            "vod_id": "1", "vod_name": "健康节点影片", "type_name": "电影",
            "vod_play_url": "正片$https://media.example.com/movie.m3u8",
        }]}), "final_url": url}

    monkeypatch.setattr(catalog_module, "fetch_remote_config", fake_fetch)
    response = client.get("/api/v1/catalog/search", params={"keyword": "健康节点影片"})
    assert response.status_code == 200
    data = response.json()
    assert data["site_count"] == 1
    assert len(requested) == 1
    assert "healthy.example.com" in requested[0]
    assert "legacy.example.com" not in requested[0]


def test_catalog_search_does_not_fallback_to_unhealthy_extracted_endpoint(client, monkeypatch):
    source_id = _add_source(client, "已提取配置", "tvbox_config", "https://config.example.com/tvbox.json")
    with db_module.SessionLocal() as db:
        endpoint = SiteEndpoint(
            identity_key="b" * 64,
            name="隔离站点",
            api="https://quarantined.example.com/api",
            api_kind="url",
            site_type=1,
            searchable=True,
            quick_search=True,
            filterable=True,
            status="quarantined",
        )
        db.add(endpoint)
        db.flush()
        db.add(SourceSiteLink(source_id=source_id, site_id=endpoint.id,
                              source_site_name="隔离站点"))
        db.commit()

    async def unexpected_fetch(url):
        raise AssertionError(f"不应请求未健康节点：{url}")

    monkeypatch.setattr(catalog_module, "fetch_remote_config", unexpected_fetch)
    response = client.get("/api/v1/catalog/search", params={"keyword": "不应执行"})
    assert response.status_code == 200
    assert response.json()["site_count"] == 0


def test_catalog_search_cancels_pending_sites_at_total_timeout(client, monkeypatch):
    _add_source(client, "慢站点", "cms_json", "https://slow.example.com/api")
    monkeypatch.setattr(catalog_module, "SEARCH_TOTAL_TIMEOUT", 0.01)
    cancelled = []

    async def slow_fetch(url):
        try:
            await asyncio.sleep(1)
        except asyncio.CancelledError:
            cancelled.append(url)
            raise

    monkeypatch.setattr(catalog_module, "fetch_remote_config", slow_fetch)
    response = client.get("/api/v1/catalog/search", params={"keyword": "超时测试"})
    assert response.status_code == 200
    assert response.json()["failed_count"] == 1
    assert "超过" in response.json()["failures"][0]["error"]
    assert cancelled



def test_tvbox_cache_invalidates_when_source_url_changes(client, monkeypatch):
    import asyncio
    from app.models import Source

    source_id = _add_source(client, "可变配置", "tvbox_config", "https://old.example.com/tvbox.json")

    async def fake_fetch(url):
        host = "old-site.example.com" if "old.example.com" in url else "new-site.example.com"
        return {
            "status_code": 200,
            "content": json.dumps({"sites": [{
                "key": "cms", "name": "CMS", "type": 1,
                "api": f"https://{host}/api",
            }]}),
            "final_url": url,
        }

    monkeypatch.setattr(catalog_module, "fetch_remote_config", fake_fetch)
    with db_module.SessionLocal() as db:
        first = asyncio.run(catalog_module.expand_searchable_sites(db))
        assert first[0]["api"] == "https://old-site.example.com/api"
        source = db.get(Source, source_id)
        source.url = "https://new.example.com/tvbox.json"
        db.commit()
        db.expire_all()
        second = asyncio.run(catalog_module.expand_searchable_sites(db))
        assert second[0]["api"] == "https://new-site.example.com/api"



def test_catalog_search_total_timeout_includes_site_expansion(client, monkeypatch):
    async def slow_expand(db):
        await asyncio.sleep(1)

    monkeypatch.setattr(catalog_module, "expand_searchable_sites", slow_expand)
    monkeypatch.setattr(catalog_module, "SEARCH_TOTAL_TIMEOUT", 0.01)
    response = client.get("/api/v1/catalog/search", params={"keyword": "准备超时"})
    assert response.status_code == 200
    data = response.json()
    assert data["failed_count"] == 1
    assert data["site_count"] == 0
    assert "配置读取" in data["failures"][0]["error"]
