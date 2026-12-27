import hashlib

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app import db as db_module
from app.core.config import settings
from app.main import app
from app.models import SiteEndpoint

ADMIN = {"X-Admin-Token": "publish-admin-test"}


@pytest.fixture
def client(tmp_path):
    settings.admin_token = "publish-admin-test"
    settings.publish_token = "stable-subscription-secret"
    engine = create_engine(
        f"sqlite:///{tmp_path / 'publish.db'}",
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


def add_endpoint(name, *, status="healthy", site_type=1, api_kind="url", searchable=True):
    with db_module.SessionLocal() as db:
        row = SiteEndpoint(
            identity_key=hashlib.sha256(name.encode("utf-8")).hexdigest(),
            name=name,
            site_key=name,
            api=f"https://example.org/{name}/api.php",
            api_kind=api_kind,
            site_type=site_type,
            searchable=searchable,
            quick_search=True,
            filterable=True,
            status=status,
        )
        db.add(row)
        db.commit()


def test_publish_only_l2_healthy_searchable_endpoints_and_stable_snapshot(client):
    add_endpoint("keep")
    add_endpoint("degraded", status="degraded")
    add_endpoint("pending", status="pending")
    add_endpoint("not-searchable", searchable=False)
    add_endpoint("plugin", site_type=3, api_kind="plugin")

    response = client.post("/api/v1/publish/snapshot", headers=ADMIN)
    assert response.status_code == 201
    assert response.json()["source_count"] == 1

    published = client.get("/p/stable-subscription-secret.json")
    assert published.status_code == 200
    assert [site["name"] for site in published.json()["sites"]] == ["keep"]
    assert published.headers["etag"] == f'"{response.json()["sha256"]}"'


def test_publish_requires_snapshot_and_secret(client):
    assert client.get("/p/wrong.json").status_code == 404
    assert client.get("/p/stable-subscription-secret.json").status_code == 404
    assert client.post("/api/v1/publish/snapshot").status_code == 401


def test_publish_maps_cms_site_type_and_skips_plugins(client):
    add_endpoint("json-source", site_type=1)
    add_endpoint("xml-source", site_type=0)
    add_endpoint("spider-source", site_type=3, api_kind="plugin")

    snapshot = client.post("/api/v1/publish/snapshot", headers=ADMIN).json()
    sites = client.get("/p/stable-subscription-secret.json").json()["sites"]
    by_name = {site["name"]: site["type"] for site in sites}

    assert snapshot["source_count"] == 2
    assert by_name == {"json-source": 1, "xml-source": 0}


def test_snapshot_rollback_creates_new_immutable_version(client):
    add_endpoint("first")
    first = client.post("/api/v1/publish/snapshot", headers=ADMIN).json()
    add_endpoint("second")
    second = client.post("/api/v1/publish/snapshot", headers=ADMIN).json()
    assert second["version"] == first["version"] + 1

    rolled = client.post(
        f"/api/v1/publish/rollback/{first['id']}", headers=ADMIN
    )
    assert rolled.status_code == 201
    assert rolled.json()["version"] == second["version"] + 1
    assert rolled.json()["source_count"] == 1
    assert client.get("/p/stable-subscription-secret.json").json()["sites"][0]["name"] == "first"
