import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app import db as db_module
from app.core.config import settings
from app.main import app
from app.models import Source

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


def add_source(name, *, status="active", tier="优选", enabled=True, score=90):
    with db_module.SessionLocal() as db:
        row = Source(
            name=name, source_type="cms_json", url=f"https://example.org/{name}.json",
            status=status, quality_tier=tier, enabled=enabled, quality_score=score,
        )
        db.add(row)
        db.commit()


def test_publish_only_active_preferred_sources_and_stable_snapshot(client):
    add_source("keep")
    add_source("candidate", status="candidate")
    add_source("not-preferred", tier="普通")
    add_source("disabled", enabled=False)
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


def test_publish_maps_site_type_and_skips_unsupported(client):
    add_source("json-source")
    add_source("spider-source")
    add_source("xml-source")
    add_source("config-source")

    with db_module.SessionLocal() as db:
        rows = list(db.query(Source).order_by(Source.id).all())
        names = {row.name: row for row in rows}
        names["spider-source"].source_type = "spider"
        names["xml-source"].source_type = "cms_xml"
        names["config-source"].source_type = "tvbox_config"
        db.commit()

    snapshot = client.post("/api/v1/publish/snapshot", headers=ADMIN).json()
    sites = client.get("/p/stable-subscription-secret.json").json()["sites"]
    by_name = {site["name"]: site["type"] for site in sites}

    assert snapshot["source_count"] == 3
    assert by_name == {"json-source": 1, "spider-source": 3, "xml-source": 0}


def test_snapshot_rollback_creates_new_immutable_version(client):
    add_source("first")
    first = client.post("/api/v1/publish/snapshot", headers=ADMIN).json()
    add_source("second")
    second = client.post("/api/v1/publish/snapshot", headers=ADMIN).json()
    assert second["version"] == first["version"] + 1

    rolled = client.post(
        f"/api/v1/publish/rollback/{first['id']}", headers=ADMIN
    )
    assert rolled.status_code == 201
    assert rolled.json()["version"] == second["version"] + 1
    assert rolled.json()["source_count"] == 1
    assert client.get("/p/stable-subscription-secret.json").json()["sites"][0]["name"] == "first"
