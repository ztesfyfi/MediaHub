import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app import db as db_module
from app.api.dependencies import _failures, _lock
from app.core.config import settings
from app.main import app
from app.models import AdminAuditLog

H = {"X-Admin-Token": "test-token-123"}


@pytest.fixture
def client(tmp_path):
    settings.admin_token = "test-token-123"
    with _lock:
        _failures.clear()
    engine = create_engine(
        f"sqlite:///{tmp_path / 'uc.db'}",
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


def test_import_uc_links_and_deduplicate(client):
    response = client.post("/api/v1/uc/shares/import-text", headers=H, json={
        "content": (
            "# UC list\n"
            "4K 电影|https://drive.uc.cn/s/Abcd1234?pwd=secret\n"
            "https://drive.uc.cn/s/Abcd1234\n"
            "普通电影,https://pan.uc.cn/s/EFGH5678\n"
            "https://example.com/s/nope"
        )
    })
    assert response.status_code == 200
    data = response.json()
    assert data["created"] == 2
    assert data["duplicates"] == 1
    assert data["invalid_count"] == 1
    assert data["items"][0]["quality_label"] == "4K"
    # A title is not proof that the file itself is 4K.
    assert data["items"][0]["quality_evidence"] == "unverified"
    assert "pwd" not in data["items"][0]["share_url"]


def test_list_update_summary_and_delete(client):
    item = client.post("/api/v1/uc/shares/import-text", headers=H, json={
        "content": "示例影片|https://drive.uc.cn/s/ZXCV1234"
    }).json()["items"][0]
    sid = item["id"]
    updated = client.patch(f"/api/v1/uc/shares/{sid}", headers=H, json={
        "file_name": "示例影片.2160p.mkv",
        "file_size_bytes": 20 * 1024**4,
        "quality_label": "4K",
        "quality_evidence": "metadata_verified",
        "status": "available",
    })
    assert updated.status_code == 200
    assert updated.json()["file_size_bytes"] == 20 * 1024**4
    assert client.get("/api/v1/uc/shares?q=示例", headers=H).json()[0]["id"] == sid
    summary = client.get("/api/v1/uc/shares/summary", headers=H).json()
    assert summary["verified_4k"] == 1
    assert summary["by_evidence"]["metadata_verified"] == 1
    assert client.delete(f"/api/v1/uc/shares/{sid}", headers=H).status_code == 204


def test_reject_non_uc_and_credential_urls(client):
    response = client.post("/api/v1/uc/shares/import-text", headers=H, json={
        "content": (
            "https://example.com/s/Abcd1234\n"
            "https://drive.uc.cn/file/Abcd1234\n"
            "https://user:pass@drive.uc.cn/s/Abcd1234\n"
            "https://drive.uc.cn:8443/s/Abcd1234\n"
            "https://[invalid/s/Abcd1234"
        )
    })
    assert response.status_code == 200
    assert response.json()["created"] == 0
    assert response.json()["invalid_count"] == 5


def test_requires_admin_token(client):
    response = client.get("/api/v1/uc/shares")
    assert response.status_code == 401



def test_uc_share_mutations_are_audited(client):
    response = client.post("/api/v1/uc/shares/import-text", headers=H, json={
        "content": "审计测试|https://drive.uc.cn/s/Audit1234"
    })
    assert response.status_code == 200
    with db_module.SessionLocal() as db:
        entry = db.query(AdminAuditLog).filter(
            AdminAuditLog.action == "/api/v1/uc/shares/import-text",
            AdminAuditLog.method == "POST",
        ).one()
        assert entry.status_code == 200
        assert entry.authenticated is True
