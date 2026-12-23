"""Multi-site title search with strict single-runtime selection and result merging."""
from __future__ import annotations

import asyncio
import hashlib
import re
import time
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models import ProviderArtifact, Source
from app.services.provider_runtime import ProviderManifest, ProviderRuntimeError, run_provider

MAX_PROVIDERS = 32
MAX_ITEMS_PER_PROVIDER = 200
MAX_TOTAL_RESULTS = 500
SEARCH_CONCURRENCY = 5


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _clean_text(value: Any, limit: int = 500) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value[:limit] or None


def _safe_http_url(value: Any) -> str | None:
    if not isinstance(value, str) or len(value) > 2048:
        return None
    from urllib.parse import urlsplit

    try:
        parsed = urlsplit(value.strip())
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            return None
        if parsed.username or parsed.password:
            return None
        _ = parsed.port
    except ValueError:
        return None
    return value.strip()


def normalize_items(data: Any, source_id: int, source_name: str, runtime: str) -> list[dict]:
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        raise ProviderRuntimeError("search 响应必须包含 items 数组")
    normalized = []
    for raw in data["items"][:MAX_ITEMS_PER_PROVIDER]:
        if not isinstance(raw, dict):
            continue
        title = _clean_text(raw.get("title"), 300)
        detail_id = _clean_text(raw.get("detail_id"), 500)
        if not title or not detail_id:
            continue
        media_type = _clean_text(raw.get("media_type"), 24) or "unknown"
        year = raw.get("year")
        if not isinstance(year, int) or isinstance(year, bool) or not 1800 <= year <= 2200:
            year = None
        resource = None
        raw_resource = raw.get("resource")
        if isinstance(raw_resource, dict):
            share_url = _safe_http_url(raw_resource.get("share_url"))
            resource = {
                "provider": _clean_text(raw_resource.get("provider"), 32),
                "share_url": share_url,
                "access_code": _clean_text(raw_resource.get("access_code"), 32),
                "file_name": _clean_text(raw_resource.get("file_name"), 500),
                "quality": _clean_text(raw_resource.get("quality"), 24),
                "kind": _clean_text(raw_resource.get("kind"), 24),
            }
            resource = {key: value for key, value in resource.items() if value is not None}
        normalized.append({
            "title": title,
            "year": year,
            "media_type": media_type,
            "detail_id": detail_id,
            "poster": _safe_http_url(raw.get("poster")),
            "remarks": _clean_text(raw.get("remarks"), 200),
            "resource": resource,
            "source": {
                "source_id": source_id,
                "source_name": source_name,
                "runtime": runtime,
                "detail_id": detail_id,
            },
        })
    return normalized


def _merge_key(item: dict) -> tuple[str, int | None, str]:
    title = re.sub(r"[\\W_]+", "", item["title"].casefold())
    return title, item.get("year"), item.get("media_type", "unknown").casefold()


async def search_titles(
    db: Session, keyword: str, runtime: str, page: int, media_type: str
) -> dict:
    """Search only verified, enabled artifacts for exactly the requested runtime."""
    rows = db.execute(
        select(ProviderArtifact, Source)
        .join(Source, Source.id == ProviderArtifact.source_id)
        .where(
            ProviderArtifact.runtime == runtime,
            ProviderArtifact.enabled.is_(True),
            ProviderArtifact.verified.is_(True),
            Source.enabled.is_(True),
            Source.status == "active",
        )
        .order_by(Source.quality_score.desc().nullslast(), Source.id.asc())
        .limit(MAX_PROVIDERS)
    ).all()

    semaphore = asyncio.Semaphore(SEARCH_CONCURRENCY)

    async def run_one(artifact: ProviderArtifact, source: Source) -> dict:
        started = time.perf_counter()
        plugin_dir = (
            Path(settings.providers_dir).resolve()
            / str(source.id) / runtime / artifact.version
        )
        entry = (plugin_dir / artifact.entry).resolve()
        if plugin_dir not in entry.parents or not entry.is_file():
            raise ProviderRuntimeError("Provider 文件不存在或路径越界")
        if await asyncio.to_thread(_sha256, entry) != artifact.sha256:
            raise ProviderRuntimeError("Provider 文件 SHA-256 与登记值不一致")
        manifest = ProviderManifest(
            plugin_id=f"source-{source.id}",
            runtime=runtime,
            entry=artifact.entry,
            capabilities=tuple(artifact.capabilities or ()),
            timeout_seconds=artifact.timeout_seconds,
        )
        params = {"keyword": keyword, "page": page, "media_type": media_type}
        async with semaphore:
            data = await run_provider(manifest, plugin_dir, "search", params)
        items = normalize_items(data, source.id, source.name, runtime)
        if media_type != "all":
            items = [item for item in items if item["media_type"] in {media_type, "unknown"}]
        return {
            "source_id": source.id,
            "source_name": source.name,
            "runtime": runtime,
            "status": "ok",
            "duration_ms": round((time.perf_counter() - started) * 1000),
            "result_count": len(items),
            "items": items,
        }

    outcomes = await asyncio.gather(
        *(run_one(artifact, source) for artifact, source in rows),
        return_exceptions=True,
    )
    provider_stats = []
    merged: dict[tuple[str, int | None, str], dict] = {}
    for (artifact, source), outcome in zip(rows, outcomes, strict=True):
        if isinstance(outcome, asyncio.CancelledError):
            raise outcome
        if isinstance(outcome, Exception):
            provider_stats.append({
                "source_id": source.id,
                "source_name": source.name,
                "runtime": runtime,
                "status": "error",
                "result_count": 0,
                "error": str(outcome)[:300],
            })
            continue
        provider_stats.append({key: value for key, value in outcome.items() if key != "items"})
        for item in outcome["items"]:
            key = _merge_key(item)
            if key not in merged:
                merged[key] = {
                    "title": item["title"],
                    "year": item["year"],
                    "media_type": item["media_type"],
                    "poster": item["poster"],
                    "remarks": item["remarks"],
                    "sources": [],
                }
            target = merged[key]
            if not target["poster"] and item["poster"]:
                target["poster"] = item["poster"]
            if not target["remarks"] and item["remarks"]:
                target["remarks"] = item["remarks"]
            target["sources"].append({
                **item["source"],
                "resource": item["resource"],
            })

    results = sorted(
        merged.values(),
        key=lambda item: (-len(item["sources"]), item["title"].casefold()),
    )[:MAX_TOTAL_RESULTS]
    return {
        "keyword": keyword,
        "runtime": runtime,
        "page": page,
        "media_type": media_type,
        "provider_count": len(rows),
        "success_count": sum(item["status"] == "ok" for item in provider_stats),
        "failed_count": sum(item["status"] == "error" for item in provider_stats),
        "result_count": len(results),
        "providers": provider_stats,
        "results": results,
        "message": (
            "没有已验证并启用的该运行时资源站。" if not rows
            else "搜索完成；单站失败不会影响其他资源站。"
        ),
    }
