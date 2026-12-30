from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from fastapi.testclient import TestClient
import pytest

from app import db as db_module
from app.core.config import Settings, settings
from app.main import app
from app.models import AdminAuditLog, AdminTokenState

INITIAL = {"X-Admin-Token": "security-test-initial"}


@pytest.fixture
def client(tmp_path):
    settings.admin_token = "security-test-initial"
    engine = create_engine(
        f"sqlite:///{tmp_path / 'security.db'}",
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


def test_online_token_rotation_and_grace_window(client):
    rotated = client.post(
        "/api/v1/admin/security/token/rotate",
        headers=INITIAL,
        json={"grace_seconds": 120},
    )
    assert rotated.status_code == 200
    new_token = rotated.json()["admin_token"]
    assert len(new_token) >= 40

    # Previous token remains valid during grace but cannot rotate again.
    assert client.get("/api/v1/admin/security/audit", headers=INITIAL).status_code == 200
    assert client.post(
        "/api/v1/admin/security/token/rotate",
        headers=INITIAL,
        json={"grace_seconds": 0},
    ).status_code == 403

    new_headers = {"X-Admin-Token": new_token}
    assert client.get("/api/v1/admin/security/audit", headers=new_headers).status_code == 200
    assert client.post(
        "/api/v1/admin/security/token/rotate",
        headers=new_headers,
        json={"grace_seconds": 0},
    ).status_code == 200

    # The first token is no longer accepted after the second rotation with zero grace.
    assert client.get("/api/v1/admin/security/audit", headers=INITIAL).status_code == 401


def test_admin_audit_records_actions_without_credentials(client):
    response = client.post(
        "/api/v1/admin/security/token/rotate",
        headers=INITIAL,
        json={"grace_seconds": 0},
    )
    assert response.status_code == 200
    new_token = response.json()["admin_token"]
    logs = client.get(
        "/api/v1/admin/security/audit",
        headers={"X-Admin-Token": new_token},
    )
    assert logs.status_code == 200
    assert any(
        row["action"] == "/api/v1/admin/security/token/rotate"
        and row["method"] == "POST"
        and row["status_code"] == 200
        and row["authenticated"] is True
        for row in logs.json()
    )
    with db_module.SessionLocal() as db:
        assert db.query(AdminTokenState).count() == 1
        assert db.query(AdminAuditLog).count() >= 1
        assert new_token not in repr(db.query(AdminTokenState).first().__dict__)


def test_previous_token_cannot_be_used_after_zero_grace_rotation(client):
    rotated = client.post(
        "/api/v1/admin/security/token/rotate",
        headers=INITIAL,
        json={"grace_seconds": 0},
    )
    assert rotated.status_code == 200
    assert client.get("/api/v1/admin/security/audit", headers=INITIAL).status_code == 401


def test_production_requires_strong_distinct_tokens():
    valid = Settings(
        environment="production",
        admin_token="a" * 64,
        provider_runner_url="http://provider-runner:8090",
        provider_runner_token="b" * 64,
        publish_token="c" * 64,
    )
    valid.validate_production_security()

    duplicate = Settings(
        environment="production",
        admin_token="a" * 64,
        provider_runner_url="http://provider-runner:8090",
        provider_runner_token="a" * 64,
        publish_token="c" * 64,
    )
    with pytest.raises(RuntimeError, match="互不相同"):
        duplicate.validate_production_security()

    weak = Settings(
        environment="production",
        admin_token="short",
        provider_runner_url="http://provider-runner:8090",
        provider_runner_token="b" * 64,
    )
    with pytest.raises(RuntimeError, match="至少 32"):
        weak.validate_production_security()

    missing_runner = Settings(
        environment="production",
        admin_token="a" * 64,
        provider_runner_token="b" * 64,
    )
    with pytest.raises(RuntimeError, match="Provider Runner 地址"):
        missing_runner.validate_production_security()

    missing_publish = Settings(
        environment="production",
        admin_token="a" * 64,
        provider_runner_url="http://provider-runner:8090",
        provider_runner_token="b" * 64,
    )
    with pytest.raises(RuntimeError, match="MEDIAHUB_PUBLISH_TOKEN"):
        missing_publish.validate_production_security()
