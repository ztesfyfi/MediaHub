"""路由层集成测试：验证检测端点与列表接口的状态回填。

使用 TestClient 走完整 HTTP 链路；每个测试用独立临时数据库，
通过替换 app.db 的 engine/sessionmaker 实现隔离，避免模块级单例污染。
"""
import json
import time

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app import db as db_module
from app.core.config import settings
from app.main import app
from app.services import probe as probe_module

H = {"X-Admin-Token": "test-token-123"}


@pytest.fixture(autouse=True)
def isolated_db(tmp_path, monkeypatch):
    """每个测试换成独立的 SQLite 文件库并重建表。"""
    from app.api import dependencies as deps

    settings.admin_token = "test-token-123"
    with deps._lock:
        deps._failures.clear()
    engine = create_engine(
        f"sqlite:///{tmp_path / 't.db'}",
        connect_args={"check_same_thread": False},
    )
    db_module.engine = engine
    db_module.SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
    db_module.init_db()
    yield
    engine.dispose()


@pytest.fixture(autouse=True)
def fake_network(monkeypatch):
    async def fake_fetch(url):
        return {
            "status_code": 200,
            "content": json.dumps({"sites": [{"key": "a", "name": "A", "type": 1, "api": "https://example.com/api"}]}),
            "final_url": url,
        }
    monkeypatch.setattr(probe_module, "fetch_remote_config", fake_fetch)


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c


def _add_source(client, name, url):
    return client.post("/api/v1/sources", headers=H, json={
        "name": name, "source_type": "tvbox_config", "url": url
    })


def test_probe_then_list_reports_last_status(client):
    created = _add_source(client, "测试源", "https://example.com/tvbox.json")
    assert created.status_code == 201
    sid = created.json()["id"]

    probed = client.post(f"/api/v1/sources/{sid}/probe", headers=H)
    assert probed.status_code == 200
    assert probed.json()["status"] == "ok"

    listed = client.get("/api/v1/sources", headers=H)
    assert listed.status_code == 200
    assert listed.json()[0]["last_check_status"] == "ok"


def _wait_task(client, task_id, timeout=5.0):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        response = client.get(f"/api/v1/tasks/{task_id}", headers=H)
        assert response.status_code == 200
        last = response.json()
        if last["status"] in {"done", "failed"}:
            return last
        time.sleep(0.05)
    return last


def test_probe_all_runs_as_background_task(client):
    _add_source(client, "源1", "https://example.com/a.json")
    _add_source(client, "源2", "https://example.com/b.json")
    started = client.post("/api/v1/sources/probe-all", headers=H)
    assert started.status_code == 202
    task_id = started.json()["task_id"]

    task = _wait_task(client, task_id)
    assert task["status"] == "done"
    assert task["total"] == 2
    assert task["processed"] == 2
    assert task["success"] == 2
    assert len(task["logs"]) >= 3

    listed = client.get("/api/v1/sources", headers=H)
    assert listed.status_code == 200
    assert all(row["last_check_status"] == "ok" for row in listed.json())


def test_auth_failure_is_rate_limited(client):
    for _ in range(5):
        response = client.get("/api/v1/sources", headers={"X-Admin-Token": "wrong"})
        assert response.status_code == 401
    response = client.get("/api/v1/sources", headers={"X-Admin-Token": "wrong"})
    assert response.status_code == 429



def test_bulk_import_text_creates_candidates_and_reports_duplicates(client):
    _add_source(client, "已有来源", "https://example.com/existing.json")
    response = client.post(
        "/api/v1/sources/import-text",
        headers=H,
        json={
            "content": (
                "# source list\n"
                "Existing,https://example.com/existing.json\n"
                "New source|https://example.com/new.json\n"
                "not-a-url\n"
            ),
            "source_type": "tvbox_config",
            "source_group": "测试清单",
        },
    )

    assert response.status_code == 200
    result = response.json()
    assert result["created"] == 1
    assert result["duplicates"] == 1
    assert result["invalid_count"] == 1
    assert result["items"][0]["name"] == "New source"
    assert result["errors"][0]["line"] == "4"

    listed = client.get("/api/v1/sources", headers=H)
    assert listed.status_code == 200
    imported = next(row for row in listed.json() if row["url"] == "https://example.com/new.json")
    assert imported["status"] == "candidate"
    assert imported["source_group"] == "测试清单"



def test_source_cannot_be_promoted_without_preferred_quality(client):
    created = _add_source(client, "未评分来源", "https://example.com/unrated.json")
    source_id = created.json()["id"]
    rejected = client.patch(
        f"/api/v1/sources/{source_id}",
        headers=H,
        json={"status": "active"},
    )
    assert rejected.status_code == 409

    with db_module.SessionLocal() as db:
        from app.models import Source
        source = db.get(Source, source_id)
        source.quality_score = 85
        source.quality_tier = "优选"
        db.commit()

    promoted = client.patch(
        f"/api/v1/sources/{source_id}",
        headers=H,
        json={"status": "active"},
    )
    assert promoted.status_code == 200
    assert promoted.json()["status"] == "active"



def test_failed_manual_probe_does_not_reenable_disabled_source(client, monkeypatch):
    created = _add_source(client, "手动停用来源", "https://example.com/disabled.json")
    source_id = created.json()["id"]
    disabled = client.patch(
        f"/api/v1/sources/{source_id}",
        headers=H,
        json={"status": "disabled"},
    )
    assert disabled.status_code == 200
    assert disabled.json()["enabled"] is False

    async def failed_probe(url, level="L1"):
        return {
            "status": "fail", "level": level, "http_status": 503,
            "response_ms": 10, "message": "模拟检测失败",
        }

    monkeypatch.setattr(probe_module, "probe_source", failed_probe)
    response = client.post(f"/api/v1/sources/{source_id}/probe", headers=H)
    assert response.status_code == 200
    with db_module.SessionLocal() as db:
        from app.models import Source
        source = db.get(Source, source_id)
        assert source.status == "disabled"
        assert source.enabled is False


def test_classification_does_not_override_manual_disabled_state(client, monkeypatch):
    from app.services import source_check

    created = _add_source(client, "人工停用淘汰来源", "https://example.com/disabled-classification.json")
    source_id = created.json()["id"]
    disabled = client.patch(
        f"/api/v1/sources/{source_id}",
        headers=H,
        json={"status": "disabled"},
    )
    assert disabled.status_code == 200

    monkeypatch.setattr(source_check, "score_source", lambda result: (10, "淘汰"))

    async def successful_probe(url, level="L1"):
        return {
            "status": "ok", "level": level, "http_status": 200,
            "response_ms": 10, "message": "可访问",
        }

    monkeypatch.setattr(probe_module, "probe_source", successful_probe)
    response = client.post(f"/api/v1/sources/{source_id}/probe", headers=H)
    assert response.status_code == 200

    with db_module.SessionLocal() as db:
        from app.models import Source
        source = db.get(Source, source_id)
        assert source.status == "disabled"
        assert source.enabled is False
        assert source.quality_tier == "淘汰"
