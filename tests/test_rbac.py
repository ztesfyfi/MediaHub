from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from fastapi.testclient import TestClient
from starlette.requests import Request
from app.api.dependencies import _permission_for, _client_key
import pytest

from app import db as db_module
from app.core.config import settings
from app.main import app

ADMIN = {"X-Admin-Token": "rbac-admin-initial"}


@pytest.fixture
def client(tmp_path):
    settings.admin_token = "rbac-admin-initial"
    engine = create_engine(f"sqlite:///{tmp_path / 'rbac.db'}", connect_args={"check_same_thread": False})
    db_module.engine = engine
    db_module.SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
    db_module.init_db()
    with TestClient(app) as test_client:
        yield test_client
    engine.dispose()


def _create(client, username, role):
    response = client.post("/api/v1/admin/users", headers=ADMIN, json={"username": username, "role": role})
    assert response.status_code == 201
    return response.json()["api_token"]


def test_user_token_is_returned_once_and_only_hash_is_persisted(client):
    token = _create(client, "reader_one", "viewer")
    assert len(token) >= 40
    with db_module.SessionLocal() as db:
        user = db.query(__import__("app.models", fromlist=["AdminUser"]).AdminUser).filter_by(username="reader_one").one()
        assert token not in user.token_hash
        assert len(user.token_hash) == 64
    assert client.get("/api/v1/sources", headers={"X-Admin-Token": token}).status_code == 200


def test_viewer_can_read_but_cannot_mutate(client):
    token = _create(client, "reader_two", "viewer")
    headers = {"X-Admin-Token": token}
    assert client.get("/api/v1/sources", headers=headers).status_code == 200
    assert client.post("/api/v1/sources", headers=headers, json={
        "name": "blocked", "source_type": "cms_json", "url": "https://example.com/api"
    }).status_code == 403
    assert client.get("/api/v1/admin/users", headers=headers).status_code == 403


def test_operator_can_manage_sources_but_not_providers_or_users(client):
    token = _create(client, "ops_one", "operator")
    headers = {"X-Admin-Token": token}
    response = client.post("/api/v1/sources", headers=headers, json={
        "name": "operator source", "source_type": "cms_json", "url": "https://example.com/operator-api"
    })
    assert response.status_code == 201
    assert client.post("/api/v1/admin/users", headers=headers, json={"username": "bad_user"}).status_code == 403
    assert client.post("/api/v1/providers/1/enable", headers=headers).status_code in {403, 404, 405}


def test_publisher_can_publish_but_cannot_edit_sources(client):
    token = _create(client, "publisher_one", "publisher")
    headers = {"X-Admin-Token": token}
    assert client.post("/api/v1/publish/snapshot", headers=headers).status_code == 201
    assert client.post("/api/v1/sources", headers=headers, json={
        "name": "blocked publisher", "source_type": "cms_json", "url": "https://example.com/publisher-api"
    }).status_code == 403


def test_revoked_user_token_is_immediately_rejected(client):
    token = _create(client, "revoke_me", "viewer")
    headers = {"X-Admin-Token": token}
    users = client.get("/api/v1/admin/users", headers=ADMIN).json()
    user_id = next(user["id"] for user in users if user["username"] == "revoke_me")
    assert client.post(f"/api/v1/admin/users/{user_id}/revoke", headers=ADMIN).status_code == 200
    assert client.get("/api/v1/sources", headers=headers).status_code == 401


def test_last_admin_cannot_be_demoted_or_revoked(client):
    users = client.get("/api/v1/admin/users", headers=ADMIN)
    assert users.status_code == 200
    # The legacy shared token is a separate compatibility identity; create one
    # explicit admin and verify it cannot remove the final individual admin.
    token = _create(client, "sole_admin", "admin")
    rows = client.get("/api/v1/admin/users", headers=ADMIN).json()
    user_id = next(user["id"] for user in rows if user["username"] == "sole_admin")
    assert client.patch(f"/api/v1/admin/users/{user_id}/role", headers=ADMIN,
                        json={"role": "viewer"}).status_code == 409
    assert client.post(f"/api/v1/admin/users/{user_id}/revoke", headers=ADMIN).status_code == 409
    assert client.get("/api/v1/sources", headers={"X-Admin-Token": token}).status_code == 200


def test_revoked_user_can_be_reactivated_by_admin(client):
    token = _create(client, "reactivate_me", "viewer")
    rows = client.get("/api/v1/admin/users", headers=ADMIN).json()
    user_id = next(user["id"] for user in rows if user["username"] == "reactivate_me")
    assert client.post(f"/api/v1/admin/users/{user_id}/revoke", headers=ADMIN).status_code == 200
    assert client.get("/api/v1/sources", headers={"X-Admin-Token": token}).status_code == 401
    response = client.post(f"/api/v1/admin/users/{user_id}/activate", headers=ADMIN)
    assert response.status_code == 200
    assert client.get("/api/v1/sources", headers={"X-Admin-Token": token}).status_code == 200


def test_unclassified_write_routes_fail_closed():
    def request(path, method):
        return Request({
            "type": "http", "http_version": "1.1", "method": method,
            "scheme": "http", "path": path, "raw_path": path.encode(),
            "query_string": b"", "headers": [], "client": ("127.0.0.1", 1234),
            "server": ("testserver", 80),
        })

    assert _permission_for(request("/api/v1/new-admin-action", "POST")) == "admin"
    assert _permission_for(request("/api/v1/new-read-endpoint", "GET")) == "admin"
    assert _permission_for(request("/api/v1/sources-extra", "POST")) == "admin"
    assert _permission_for(request("/api/v1/sources/1", "PATCH")) == "sources:write"


def test_client_key_does_not_trust_spoofed_forwarded_for(monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "trusted_proxies", "")
    req = Request({
        "type": "http", "http_version": "1.1", "method": "GET",
        "scheme": "http", "path": "/", "raw_path": b"/",
        "query_string": b"", "headers": [(b"x-forwarded-for", b"203.0.113.99")],
        "client": ("192.0.2.10", 1234), "server": ("testserver", 80),
    })
    assert _client_key(req) == "192.0.2.10"


def test_client_key_uses_forwarded_chain_only_from_trusted_proxy(monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "trusted_proxies", "10.0.0.0/8")
    req = Request({
        "type": "http", "http_version": "1.1", "method": "GET",
        "scheme": "http", "path": "/", "raw_path": b"/",
        "query_string": b"",
        "headers": [(b"x-forwarded-for", b"203.0.113.99, 198.51.100.5")],
        "client": ("10.0.0.2", 1234), "server": ("testserver", 80),
    })
    assert _client_key(req) == "198.51.100.5"
