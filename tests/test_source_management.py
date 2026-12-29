from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app import db as db_module
from app.api.dependencies import _failures, _lock
from app.core.config import settings
from app.main import app
from app.models import Source, SourceCheck

H = {"X-Admin-Token": "source-admin-test"}


@pytest.fixture
def client(tmp_path):
    settings.admin_token = "source-admin-test"
    with _lock:
        _failures.clear()
    engine = create_engine(
        f"sqlite:///{tmp_path / 'sources.db'}",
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


def add_source(name, *, status="candidate", score=50, tier="观察", enabled=True):
    with db_module.SessionLocal() as db:
        row = Source(
            name=name, source_type="cms_json", url=f"https://example.org/{name}.json",
            status=status, enabled=enabled, quality_score=score, quality_tier=tier,
            last_checked_at=datetime.now(timezone.utc),
        )
        db.add(row)
        db.commit()
        db.refresh(row)
        return row.id


def test_source_filters_by_quality_score_and_latest_check(client):
    preferred = add_source("preferred", score=92, tier="优选")
    add_source("ordinary", score=55, tier="观察")
    with db_module.SessionLocal() as db:
        db.add(SourceCheck(
            source_id=preferred, level="L2", status="ok", response_ms=300,
            site_count=12, searchable=True,
        ))
        db.commit()

    response = client.get(
        "/api/v1/sources?quality_tier=优选&min_score=80&last_check_status=ok",
        headers=H,
    )
    assert response.status_code == 200
    assert [item["id"] for item in response.json()] == [preferred]


def test_source_list_prioritizes_quarantined_then_latest_failed(client):
    ordinary = add_source("ordinary-order", status="candidate")
    failed = add_source("failed-order", status="candidate")
    quarantined = add_source("quarantined-order", status="quarantined")
    with db_module.SessionLocal() as db:
        db.add(SourceCheck(
            source_id=failed, level="L1", status="fail", response_ms=9000,
            site_count=0, searchable=False,
        ))
        db.commit()

    response = client.get("/api/v1/sources", headers=H)
    assert response.status_code == 200
    ids = [item["id"] for item in response.json()]
    assert ids.index(quarantined) < ids.index(failed) < ids.index(ordinary)


def test_bulk_enable_and_quarantine(client):
    disabled = add_source("disabled", status="disabled", enabled=False)
    active = add_source("active", status="active", enabled=True)
    enabled = client.post(
        "/api/v1/sources/bulk-action",
        headers=H,
        json={"action": "enable", "ids": [disabled]},
    )
    assert enabled.status_code == 200
    with db_module.SessionLocal() as db:
        row = db.get(Source, disabled)
        assert row.status == "candidate"
        assert row.enabled is True

    quarantined = client.post(
        "/api/v1/sources/bulk-action",
        headers=H,
        json={"action": "quarantine", "ids": [active]},
    )
    assert quarantined.status_code == 200
    with db_module.SessionLocal() as db:
        row = db.get(Source, active)
        assert row.status == "quarantined"
        assert row.enabled is True


def test_bulk_delete_clears_duplicate_references(client):
    target = add_source("target")
    duplicate = add_source("duplicate")
    with db_module.SessionLocal() as db:
        row = db.get(Source, duplicate)
        row.duplicate_of = target
        db.commit()

    response = client.post(
        "/api/v1/sources/bulk-action",
        headers=H,
        json={"action": "delete", "ids": [target]},
    )
    assert response.status_code == 200
    assert response.json()["deleted"] == 1
    with db_module.SessionLocal() as db:
        assert db.get(Source, target) is None
        assert db.get(Source, duplicate).duplicate_of is None


def test_bulk_action_rejects_duplicate_ids(client):
    response = client.post(
        "/api/v1/sources/bulk-action",
        headers=H,
        json={"action": "enable", "ids": [1, 1]},
    )
    assert response.status_code == 422


def test_l1_failure_quarantines_and_success_restores_preferred_active_source(client):
    from app.services.source_check import record_check

    source_id = add_source("recoverable-active", status="active", score=92, tier="优选")
    with db_module.SessionLocal() as db:
        source = db.get(Source, source_id)
        record_check(db, source, {
            "level": "L1", "status": "fail", "response_ms": 9000,
            "site_count": 0, "message": "temporary timeout",
        })
        assert source.status == "quarantined"
        assert source.enabled is True
        assert source.source_metadata["quarantined_from"] == "active"

    with db_module.SessionLocal() as db:
        source = db.get(Source, source_id)
        record_check(db, source, {
            "level": "L1", "status": "ok", "detected_type": "cms_json",
            "response_ms": 500, "site_count": 5, "searchable": True,
            "message": "recovered",
        })
        assert source.status == "active"
        assert source.enabled is True
        assert "quarantined_from" not in source.source_metadata
