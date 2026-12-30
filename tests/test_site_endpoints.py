from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

from app.db import Base
from app.models import SiteEndpoint, Source, SourceSiteLink
from app.services.site_endpoints import upsert_extracted_sites


def _database():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    return engine


def _source(db: Session, name: str, url: str) -> Source:
    source = Source(
        name=name,
        source_type="tvbox_config",
        url=url,
        status="candidate",
        enabled=True,
    )
    db.add(source)
    db.flush()
    return source


def _site(name: str = "CMS") -> dict:
    return {
        "key": name.lower(),
        "name": name,
        "api": "https://Example.com/api.php/",
        "api_kind": "url",
        "type": 0,
        "searchable": True,
        "quickSearch": True,
        "filterable": True,
        "jar_present": False,
        "ext_present": False,
    }


def test_same_endpoint_from_multiple_configs_is_one_node_with_two_provenance_links():
    engine = _database()
    with Session(engine) as db:
        first = _source(db, "config A", "https://config-a.example/tvbox.json")
        second = _source(db, "config B", "https://config-b.example/tvbox.json")
        a = upsert_extracted_sites(db, first, [_site("CMS A")])
        b = upsert_extracted_sites(db, second, [_site("CMS B")])
        db.commit()

        assert a["new_nodes"] == 1
        assert b["new_nodes"] == 0
        assert b["new_source_links"] == 1
        assert db.scalar(select(func.count(SiteEndpoint.id))) == 1
        assert db.scalar(select(func.count(SourceSiteLink.id))) == 2
        node = db.scalar(select(SiteEndpoint))
        assert node.api == "https://example.com/api.php"
        assert node.status == "pending"
        assert node.searchable is True


def test_plugin_provider_is_recorded_but_not_marked_as_http_probeable():
    engine = _database()
    with Session(engine) as db:
        source = _source(db, "config", "https://config.example/tvbox.json")
        plugin = {
            "key": "plugin",
            "name": "Plugin provider",
            "api": "csp_DemoGuard",
            "api_kind": "plugin",
            "type": 3,
            "searchable": True,
        }
        result = upsert_extracted_sites(db, source, [plugin])
        db.commit()
        node = db.scalar(select(SiteEndpoint))
        assert result["new_nodes"] == 1
        assert node.api_kind == "plugin"
        assert node.status == "unsupported"


def _endpoint(db: Session, identity: str, status: str, site_type: int = 1, api_kind: str = "url", checked_at=None):
    import hashlib

    node = SiteEndpoint(
        identity_key=hashlib.sha256(identity.encode("utf-8")).hexdigest(),
        name=identity,
        api=f"https://{identity}.example/api.php",
        api_kind=api_kind,
        site_type=site_type,
        searchable=True,
        quick_search=True,
        filterable=True,
        status=status,
        last_checked_at=checked_at,
    )
    db.add(node)
    db.flush()
    return node


def test_due_probe_retries_degraded_and_quarantined_and_refreshes_healthy(monkeypatch):
    from datetime import timedelta

    import asyncio

    from app.models import utc_now
    from app.services import site_probe

    engine = _database()
    with Session(engine) as db:
        now = utc_now()
        pending = _endpoint(db, "pending", "pending")
        stale_degraded = _endpoint(db, "stale-degraded", "degraded", checked_at=now - timedelta(hours=2))
        recent_degraded = _endpoint(db, "recent-degraded", "degraded", checked_at=now - timedelta(minutes=10))
        stale_healthy = _endpoint(db, "stale-healthy", "healthy", checked_at=now - timedelta(days=2))
        stale_quarantine = _endpoint(db, "stale-quarantine", "quarantined", checked_at=now - timedelta(days=2))
        _endpoint(db, "unsupported", "unsupported", api_kind="plugin")
        db.commit()

        called = []

        async def fake_probe(session, node, level):
            called.append((node.id, level))
            if level == "L1":
                node.status = "degraded"
            else:
                node.status = "healthy"
            return {"status": "ok", "level": level}

        monkeypatch.setattr(site_probe, "probe_site_endpoint", fake_probe)
        result = asyncio.run(site_probe.probe_due_site_endpoints(db, limit=20))

        expected_ids = {pending.id, stale_degraded.id, stale_healthy.id, stale_quarantine.id}
        assert {site_id for site_id, level in called if level == "L1"} == expected_ids
        assert len(called) == 8
        assert result["processed"] == 4
        assert result["l2_passed"] == 4
        assert recent_degraded.status == "degraded"


def test_publish_payload_contains_only_l2_healthy_http_cms_endpoints():
    from app.api.routes.publish import _payload

    engine = _database()
    with Session(engine) as db:
        _endpoint(db, "healthy-cms", "healthy", site_type=1)
        _endpoint(db, "healthy-xml", "healthy", site_type=0)
        _endpoint(db, "degraded", "degraded", site_type=1)
        _endpoint(db, "plugin", "healthy", site_type=3, api_kind="plugin")
        _endpoint(db, "unsupported-type", "healthy", site_type=3, api_kind="url")
        db.commit()

        payload = _payload(db)
        assert {item["name"] for item in payload["sites"]} == {"healthy-cms", "healthy-xml"}
        assert all(item["api"].startswith("https://") for item in payload["sites"])



def test_l2_empty_search_result_is_unknown_not_a_failure(monkeypatch):
    import asyncio
    from app.services import site_probe

    engine = _database()
    with Session(engine) as db:
        site = _endpoint(db, "empty-search", "degraded")
        previously_healthy = _endpoint(db, "previously-healthy", "healthy")
        db.commit()

        async def empty_response(url):
            return {
                "status_code": 200,
                "content": '{"code":1,"msg":"ok","list":[]}',
                "content_type": "application/json",
            }

        monkeypatch.setattr(site_probe, "fetch_remote_config", empty_response)
        result = asyncio.run(site_probe.probe_site_endpoint(db, site, "L2"))
        assert result["status"] == "unknown"
        assert site.status == "degraded"
        assert previously_healthy.status == "healthy"
        healthy_result = asyncio.run(
            site_probe.probe_site_endpoint(db, previously_healthy, "L2")
        )
        assert healthy_result["status"] == "unknown"
        assert previously_healthy.status == "healthy"
        assert site.consecutive_failures == 0
        assert "未知" in result["message"]
    engine.dispose()
