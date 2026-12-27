from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker\nfrom types import SimpleNamespace

from app.db import Base
from app.models import Source, SourceCache
from app.services import source_cache


def test_source_cache_persists_content_and_deduplicates_files(tmp_path, monkeypatch):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(source_cache, "SessionLocal", sessions)
    monkeypatch.setattr(source_cache, "settings", SimpleNamespace(source_cache_dir=str(tmp_path)))

    with sessions() as db:
        first = Source(name="A", source_type="tvbox", url="https://a.example/config")
        second = Source(name="B", source_type="tvbox", url="https://b.example/config")
        db.add_all([first, second])
        db.commit()
        first_id, second_id = first.id, second.id

    fetched = {
        "content": '{"sites":[{"key":"a"}]}',
        "content_type": "application/json",
        "etag": '"v1"',
        "last_modified": "Sat, 27 Dec 2026 00:00:00 GMT",
        "final_url": "https://a.example/config",
    }
    first_cache = source_cache.store_source_cache(first_id, fetched)
    second_cache = source_cache.store_source_cache(second_id, fetched)

    assert first_cache["sha256"] == second_cache["sha256"]
    assert first_cache["cache_path"] == second_cache["cache_path"]
    assert source_cache.read_source_cache(first_id) == fetched["content"]

    source_cache.mark_source_cache_failure(first_id, "连接超时")
    with sessions() as db:
        entry = db.scalar(select(SourceCache).where(SourceCache.source_id == first_id))
        assert entry.last_remote_status == "fail"
        assert entry.last_error == "连接超时"
        assert entry.content_sha256 == first_cache["sha256"]
        assert entry.cache_path == first_cache["cache_path"]
