import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app import db as db_module
from app.core.config import settings
from app.main import app
from app.models import Source

ADMIN = {"X-Admin-Token": "provider-test-token"}


@pytest.fixture
def client(tmp_path, monkeypatch):
    from app.api import dependencies as deps

    settings.admin_token = "provider-test-token"
    settings.providers_dir = str(tmp_path / "providers")
    with deps._lock:
        deps._failures.clear()
    engine = create_engine(
        f"sqlite:///{tmp_path / 'search.db'}",
        connect_args={"check_same_thread": False},
    )
    db_module.engine = engine
    db_module.SessionLocal = sessionmaker(
        bind=engine, autoflush=False, autocommit=False, expire_on_commit=False
    )
    db_module.init_db()
    with TestClient(app) as test_client:
        yield test_client
    engine.dispose()


def _python_provider(title: str, detail_id: str) -> bytes:
    source = f'''
import json, sys
request = json.loads(sys.stdin.readline())
item = {{
    "title": {title!r},
    "year": 2024,
    "media_type": "movie",
    "detail_id": {detail_id!r},
    "remarks": "4K",
    "resource": {{
        "provider": "uc",
        "share_url": "https://drive.uc.cn/s/Abcd1234",
        "access_code": "2468",
        "quality": "4K"
    }}
}}
if request["action"] == "detail":
    data = {{"title": item["title"], "episodes": [{{"name": "正片", "detail_id": "ep-1", "resource": item["resource"]}}]}}
else:
    data = {{"items": [item]}}
print(json.dumps({{
    "protocol": "mediahub-provider-v1",
    "request_id": request["request_id"],
    "ok": True,
    "data": data
}}, ensure_ascii=False))
'''
    return source.encode("utf-8")


def _add_active_source(client, name: str, url: str) -> int:
    response = client.post("/api/v1/sources", headers=ADMIN, json={
        "name": name, "source_type": "spider", "url": url
    })
    assert response.status_code == 201, response.text
    source_id = response.json()["id"]
    with db_module.SessionLocal() as db:
        source = db.get(Source, source_id)
        source.quality_score = 85
        source.quality_tier = "优选"
        db.commit()
    updated = client.patch(
        f"/api/v1/sources/{source_id}", headers=ADMIN, json={"status": "active"}
    )
    assert updated.status_code == 200
    return source_id


def _upload_python_provider(client, source_id: int, title: str, detail_id: str, version: str = "1.0.0") -> int:
    response = client.post(
        f"/api/v1/providers/sources/{source_id}/artifacts/upload",
        headers=ADMIN,
        data={
            "runtime": "python",
            "version": version,
            "capabilities": "search,detail",
            "timeout_seconds": "5",
        },
        files={"file": ("provider.py", _python_provider(title, detail_id), "text/x-python")},
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


def test_title_search_upload_verify_enable_and_merge(client):
    first = _add_active_source(client, "资源站 A", "https://example.com/provider-a")
    second = _add_active_source(client, "资源站 B", "https://example.org/provider-b")
    artifact_ids = [
        _upload_python_provider(client, first, "流浪地球2", "a-1"),
        _upload_python_provider(client, second, "流浪地球2", "b-2"),
    ]

    # Unverified or disabled artifacts must never be searched.
    empty = client.get("/api/v1/search", params={"keyword": "流浪地球2", "runtime": "python"})
    assert empty.status_code == 200
    assert empty.json()["provider_count"] == 0

    # A newer build replaces the active version for the same logical source/runtime.
    replacement_id = _upload_python_provider(client, first, "流浪地球2", "a-1-new", "1.1.0")
    replacement_verified = client.post(f"/api/v1/providers/{replacement_id}/verify", headers=ADMIN)
    assert replacement_verified.status_code == 200, replacement_verified.text
    old_verified = client.post(f"/api/v1/providers/{artifact_ids[0]}/verify", headers=ADMIN)
    assert old_verified.status_code == 200, old_verified.text
    assert client.patch(
        f"/api/v1/providers/{artifact_ids[0]}", headers=ADMIN, json={"enabled": True}
    ).status_code == 200
    assert client.patch(
        f"/api/v1/providers/{replacement_id}", headers=ADMIN, json={"enabled": True}
    ).status_code == 200
    old_version = client.get("/api/v1/providers", headers=ADMIN).json()
    assert next(row for row in old_version if row["id"] == artifact_ids[0])["enabled"] is False

    for artifact_id in artifact_ids[1:]:
        verified = client.post(f"/api/v1/providers/{artifact_id}/verify", headers=ADMIN)
        assert verified.status_code == 200, verified.text
        assert verified.json()["verified"] is True
        enabled = client.patch(
            f"/api/v1/providers/{artifact_id}",
            headers=ADMIN,
            json={"enabled": True},
        )
        assert enabled.status_code == 200
        assert enabled.json()["enabled"] is True

    result = client.get(
        "/api/v1/search",
        params={"keyword": "流浪地球2", "runtime": "python", "media_type": "movie"},
    )
    assert result.status_code == 200, result.text
    data = result.json()
    assert data["runtime"] == "python"
    assert data["provider_count"] == 2
    assert data["success_count"] == 2
    assert data["failed_count"] == 0
    assert data["result_count"] == 1
    assert len(data["results"][0]["sources"]) == 2
    assert {item["detail_id"] for item in data["results"][0]["sources"]} == {"a-1-new", "b-2"}
    assert data["results"][0]["sources"][0]["resource"]["access_code"] == "2468"
    detail = client.get("/api/v1/detail", params={
        "source_id": first, "detail_id": "a-1-new", "runtime": "python"
    })
    assert detail.status_code == 200, detail.text
    assert detail.json()["title"] == "流浪地球2"
    assert detail.json()["episodes"][0]["detail_id"] == "ep-1"
    assert detail.json()["episodes"][0]["resource"]["share_url"] == "https://drive.uc.cn/s/Abcd1234"


def test_search_never_falls_back_to_other_runtime(client):
    source_id = _add_active_source(client, "Python only", "https://example.com/python-only")
    artifact_id = _upload_python_provider(client, source_id, "测试影片", "python-only")
    assert client.post(f"/api/v1/providers/{artifact_id}/verify", headers=ADMIN).status_code == 200
    assert client.patch(
        f"/api/v1/providers/{artifact_id}", headers=ADMIN, json={"enabled": True}
    ).status_code == 200

    jar_result = client.get(
        "/api/v1/search", params={"keyword": "测试影片", "runtime": "jar"}
    )
    assert jar_result.status_code == 200
    assert jar_result.json()["provider_count"] == 0
    assert jar_result.json()["results"] == []


def test_provider_upload_rejects_invalid_python(client):
    source_id = _add_active_source(client, "坏插件", "https://example.com/bad-provider")
    response = client.post(
        f"/api/v1/providers/sources/{source_id}/artifacts/upload",
        headers=ADMIN,
        data={"runtime": "python", "version": "1.0.0", "capabilities": "search"},
        files={"file": ("provider.py", b"def broken(:\n", "text/x-python")},
    )
    assert response.status_code == 422


def test_homepage_opens_title_search(client):
    response = client.get("/")
    assert response.status_code == 200
    assert "MediaHub 影视搜索" in response.text
    system = client.get("/api/v1/system")
    assert system.status_code == 200
    assert system.json()["search"] == "/"



def test_provider_result_urls_reject_private_network_targets():
    from app.api.routes.detail import _safe_url
    from app.services.search_aggregator import normalize_items

    items = normalize_items({
        "items": [{
            "title": "测试片",
            "detail_id": "1",
            "poster": "http://192.168.1.10/poster.jpg",
            "resource": {"share_url": "http://10.0.0.8/share/abc"},
        }]
    }, source_id=1, source_name="provider", runtime="python")
    assert items[0]["poster"] is None
    assert items[0]["resource"] == {}
    assert _safe_url("http://127.0.0.1:8080/private.m3u8") is None
    assert _safe_url("https://example.com/public.m3u8") == "https://example.com/public.m3u8"
