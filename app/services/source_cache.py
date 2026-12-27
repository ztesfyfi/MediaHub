"""Durable cache for fetched source documents.

The cache is a last-known-good copy, not proof that the remote URL is alive.
A successful remote probe refreshes the content and metadata; a failed probe
keeps the old file while marking the remote state as failed.
"""
from __future__ import annotations

import hashlib
import logging
import os
import tempfile
from pathlib import Path

from sqlalchemy import func, select

from app.core.config import settings
from app.db import SessionLocal
from app.models import SourceCache, utc_now

logger = logging.getLogger("mediahub.source_cache")


def _cache_file(content: str) -> tuple[str, Path]:
    digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
    root = Path(settings.source_cache_dir)
    target = root / digest[:2] / f"{digest}.txt"
    return digest, target


def store_source_cache(source_id: int, fetched: dict) -> dict:
    """Atomically persist fetched content, deduplicated by SHA-256."""
    content = fetched.get("content", "")
    if not isinstance(content, str) or not content:
        raise ValueError("拒绝缓存空配置正文")
    digest, target = _cache_file(content)
    target.parent.mkdir(parents=True, exist_ok=True)
    if not target.exists():
        fd, temporary = tempfile.mkstemp(prefix=".cache-", dir=target.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, target)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)

    with SessionLocal() as db:
        entry = db.scalar(select(SourceCache).where(SourceCache.source_id == source_id))
        if entry is None:
            entry = SourceCache(source_id=source_id, content_sha256=digest, cache_path=str(target))
            db.add(entry)
        entry.content_sha256 = digest
        entry.cache_path = str(target)
        entry.content_length = len(content.encode("utf-8"))
        entry.content_type = fetched.get("content_type")
        entry.etag = fetched.get("etag")
        entry.last_modified = fetched.get("last_modified")
        entry.final_url = fetched.get("final_url")
        entry.fetched_at = utc_now()
        entry.last_remote_status = "ok"
        entry.last_error = None
        db.commit()
    return {"sha256": digest, "cache_path": str(target), "content_length": len(content.encode("utf-8"))}


def mark_source_cache_failure(source_id: int, message: str, status: str = "fail") -> None:
    """Keep cached bytes but record that the origin could not be verified."""
    with SessionLocal() as db:
        entry = db.scalar(select(SourceCache).where(SourceCache.source_id == source_id))
        if entry is not None:
            entry.last_remote_status = status if status in {"fail", "warn"} else "fail"
            entry.last_error = message[:500]
            db.commit()


def read_source_cache(source_id: int) -> str | None:
    """Read a cached document only for diagnostics/recovery, never as live proof."""
    with SessionLocal() as db:
        entry = db.scalar(select(SourceCache).where(SourceCache.source_id == source_id))
        if entry is None:
            return None
        path = Path(entry.cache_path)
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return None


def source_cache_summary() -> dict:
    with SessionLocal() as db:
        count, total_bytes = db.execute(
            select(func.count(SourceCache.id), func.coalesce(func.sum(SourceCache.content_length), 0))
        ).one()
        ok = int(db.scalar(select(func.count(SourceCache.id)).where(SourceCache.last_remote_status == "ok")) or 0)
        failed = int(db.scalar(select(func.count(SourceCache.id)).where(SourceCache.last_remote_status == "fail")) or 0)\n        warning = int(db.scalar(select(func.count(SourceCache.id)).where(SourceCache.last_remote_status == "warn")) or 0)
    return {
        "entries": int(count or 0),
        "content_bytes": int(total_bytes or 0),
        "content_mb": round(int(total_bytes or 0) / 1024 / 1024, 2),
        "remote_verified": ok,
        "remote_failed": failed,\n        "remote_warning": warning,
        "directory": settings.source_cache_dir,
        "policy": "缓存保留最后一次成功拉取的正文；缓存存在不代表远端仍有效。",
    }
