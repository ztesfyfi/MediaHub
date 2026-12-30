import hashlib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app import db as db_module
from app.core.config import settings
from app.main import app
from app.models import ProviderArtifact, SiteEndpoint, Source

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
    assert published.headers.get("last-modified")

    unchanged = client.get(
        "/p/stable-subscription-secret.json",
        headers={"If-None-Match": published.headers["etag"]},
    )
    assert unchanged.status_code == 304
    assert unchanged.content == b""
    assert unchanged.headers["etag"] == published.headers["etag"]
    assert unchanged.headers["x-mediahub-publish-version"] == "1"

    unchanged_by_date = client.get(
        "/p/stable-subscription-secret.json",
        headers={"If-Modified-Since": published.headers["last-modified"]},
    )
    assert unchanged_by_date.status_code == 304



def test_publish_preview_uses_same_endpoint_admission_rules(client):
    add_endpoint("eligible")
    add_endpoint("degraded-preview", status="degraded")
    add_endpoint("non-searchable-preview", searchable=False)
    add_endpoint("plugin-preview", site_type=3, api_kind="plugin")

    preview = client.get("/api/v1/publish/preview", headers=ADMIN)

    assert preview.status_code == 200
    data = preview.json()
    assert data["source_count"] == 1
    assert [site["name"] for site in data["sites"]] == ["eligible"]
    assert data["eligibility_policy"]["source_quality_score_is_gate"] is False
    assert data["eligibility_policy"]["source_status_is_gate"] is False
    assert client.get("/api/v1/publish/preview").status_code == 401


def test_admin_publish_status_reports_dashboard_summary(client):
    add_endpoint("healthy-dashboard")
    add_endpoint("failed-dashboard", status="degraded")
    with db_module.SessionLocal() as db:
        failed = db.query(SiteEndpoint).filter_by(name="failed-dashboard").one()
        failed.last_check_level = "L1"
        failed.last_check_status = "fail"
        db.commit()

    snapshot = client.post("/api/v1/publish/snapshot", headers=ADMIN)
    assert snapshot.status_code == 201
    status_response = client.get("/api/v1/publish/status", headers=ADMIN)
    assert status_response.status_code == 200
    data = status_response.json()
    assert data["version"] == snapshot.json()["version"]
    assert data["source_count"] == 1
    assert data["eligible_count"] == 1
    assert data["recent_l1_failures"] == 1
    assert data["subscription_path"] == "/p/stable-subscription-secret.json"
    assert client.get("/api/v1/publish/status").status_code == 401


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


def test_runtime_profiles_are_separate_and_never_fallback(client, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "providers_dir", str(tmp_path / "providers"))
    with db_module.SessionLocal() as db:
        source = Source(
            name="runtime-provider",
            source_type="provider",
            url="https://example.org/provider",
            status="active",
            enabled=True,
        )
        db.add(source)
        db.flush()
        for runtime, version, filename in (
            ("jar", "1.0.0", "provider.jar"),
            ("python", "1.0.0", "provider.py"),
        ):
            folder = Path(settings.providers_dir) / str(source.id) / runtime / version
            folder.mkdir(parents=True)
            content = b"jar-binary-test" if runtime == "jar" else b"print('provider')\\n"
            (folder / filename).write_bytes(content)
            db.add(ProviderArtifact(
                source_id=source.id,
                runtime=runtime,
                version=version,
                entry=filename,
                sha256=hashlib.sha256(content).hexdigest(),
                capabilities=["search"],
                protocol="mediahub-provider-v1",
                verified=True,
                enabled=(runtime == "jar"),
            ))
        db.commit()

    jar_profile = client.get("/p/stable-subscription-secret/jar.json")
    python_profile = client.get("/p/stable-subscription-secret/python.json")
    assert jar_profile.status_code == 200
    assert python_profile.status_code == 200
    assert jar_profile.json()["runtime"] == "jar"
    assert python_profile.json()["runtime"] == "python"
    assert len(jar_profile.json()["providers"]) == 1
    assert jar_profile.json()["providers"][0]["name"] == "runtime-provider"
    assert python_profile.json()["providers"] == []
    assert jar_profile.json()["search_endpoint"].endswith("runtime=jar")
    assert python_profile.json()["search_endpoint"].endswith("runtime=python")


def test_runtime_artifact_download_requires_enabled_verified_matching_source(client, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "providers_dir", str(tmp_path / "providers"))
    with db_module.SessionLocal() as db:
        source = Source(
            name="python-provider",
            source_type="provider",
            url="https://example.org/python-provider",
            status="active",
            enabled=True,
        )
        db.add(source)
        db.flush()
        folder = Path(settings.providers_dir) / str(source.id) / "python" / "2.0"
        folder.mkdir(parents=True)
        content = b"print('hello')\\n"
        (folder / "provider.py").write_bytes(content)
        artifact = ProviderArtifact(
            source_id=source.id,
            runtime="python",
            version="2.0",
            entry="provider.py",
            sha256=hashlib.sha256(content).hexdigest(),
            capabilities=["search"],
            protocol="mediahub-provider-v1",
            verified=True,
            enabled=True,
        )
        db.add(artifact)
        db.commit()
        artifact_id = artifact.id

    downloaded = client.get(
        f"/p/stable-subscription-secret/artifacts/{artifact_id}"
    )
    assert downloaded.status_code == 200
    assert downloaded.content == content
    assert downloaded.headers["etag"] == f'"{hashlib.sha256(content).hexdigest()}"'
    assert client.get(f"/p/wrong/artifacts/{artifact_id}").status_code == 404


def test_snapshot_creation_returns_409_during_source_probe(client):
    from app.services.tasks import tasks

    assert tasks.try_acquire_source_pool()
    try:
        response = client.post("/api/v1/publish/snapshot", headers=ADMIN)
        assert response.status_code == 409
    finally:
        tasks.release_source_pool()
