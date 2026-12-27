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
