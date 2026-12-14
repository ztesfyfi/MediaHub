"""Concurrent cross-runtime provider fan-out and deterministic result normalization."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from app.services.provider_runtime import (
    ProviderManifest,
    ProviderRuntimeError,
    run_provider,
)

MAX_PROVIDERS_PER_SEARCH = 32
MAX_ITEMS_PER_PROVIDER = 200


@dataclass(frozen=True)
class ProviderTarget:
    site_id: str
    manifest: ProviderManifest
    plugin_dir: Path
    enabled: bool = True


@dataclass(frozen=True)
class ProviderOutcome:
    site_id: str
    runtime: str
    status: str
    elapsed_ms: int
    items: tuple[dict[str, Any], ...]
    error: str | None = None


def _clean_title(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    return re.sub(r"\\s+", " ", value).strip()[:300]


def _fingerprint(item: dict[str, Any]) -> str:
    identity = {
        "title": _clean_title(item.get("title")).casefold(),
        "year": item.get("year") if isinstance(item.get("year"), int) else None,
        "media_type": item.get("media_type") if isinstance(item.get("media_type"), str) else None,
    }
    raw = json.dumps(identity, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def normalize_search_items(site_id: str, runtime: str, data: Any) -> list[dict[str, Any]]:
    """Validate the shared search result envelope and attach stable provenance."""
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        raise ProviderRuntimeError("search data 必须包含 items 数组")
    normalized: list[dict[str, Any]] = []
    for raw in data["items"][:MAX_ITEMS_PER_PROVIDER]:
        if not isinstance(raw, dict):
            continue
        title = _clean_title(raw.get("title"))
        detail_id = raw.get("detail_id")
        media_type = raw.get("media_type", "unknown")
        if not title or not isinstance(detail_id, str) or not detail_id.strip():
            continue
        if not isinstance(media_type, str):
            media_type = "unknown"
        item = {
            "title": title,
            "media_type": media_type[:32],
            "detail_id": detail_id[:512],
            "year": raw.get("year") if isinstance(raw.get("year"), int) and 1800 <= raw["year"] <= 2200 else None,
            "poster": raw.get("poster") if isinstance(raw.get("poster"), str) else None,
            "remarks": raw.get("remarks") if isinstance(raw.get("remarks"), str) else None,
            "source_site_id": site_id,
            "runtime": runtime,
        }
        item["fingerprint"] = _fingerprint(item)
        normalized.append(item)
    return normalized


async def search_providers_parallel(
    targets: Iterable[ProviderTarget],
    keyword: str,
    *,
    page: int = 1,
    media_type: str = "all",
    concurrency: int = 5,
) -> dict[str, Any]:
    """Fan out to enabled JAR/Python providers with failure isolation.

    Runtime selection remains manifest-driven. A failed JAR is never retried as
    Python (or vice versa); one site's error cannot fail the whole search.
    """
    if not isinstance(keyword, str) or not keyword.strip() or len(keyword) > 200:
        raise ValueError("keyword 必须为 1-200 个字符")
    if page < 1 or page > 1000:
        raise ValueError("page 必须在 1 到 1000 之间")
    concurrency = max(1, min(int(concurrency), 10))
    selected = [target for target in targets if target.enabled and "search" in target.manifest.capabilities]
    if len(selected) > MAX_PROVIDERS_PER_SEARCH:
        selected = selected[:MAX_PROVIDERS_PER_SEARCH]

    semaphore = asyncio.Semaphore(concurrency)

    async def invoke(target: ProviderTarget) -> ProviderOutcome:
        started = time.monotonic()
        async with semaphore:
            try:
                data = await run_provider(
                    target.manifest,
                    target.plugin_dir,
                    "search",
                    {"keyword": keyword.strip(), "page": page, "media_type": media_type},
                )
                items = normalize_search_items(target.site_id, target.manifest.runtime, data)
                return ProviderOutcome(target.site_id, target.manifest.runtime, "success",
                                       int((time.monotonic() - started) * 1000), tuple(items))
            except Exception as exc:  # isolate individual providers, including malformed payloads
                message = str(exc)[:500]
                state = (
                    "runtime_unavailable"
                    if target.manifest.runtime == "jar" and message.startswith("无法启动 Provider:")
                    else "failed"
                )
                return ProviderOutcome(target.site_id, target.manifest.runtime, state,
                                       int((time.monotonic() - started) * 1000), (), message)

    outcomes = await asyncio.gather(*(invoke(target) for target in selected))
    merged: dict[str, dict[str, Any]] = {}
    for outcome in outcomes:
        for item in outcome.items:
            key = item["fingerprint"]
            existing = merged.get(key)
            if existing is None:
                merged[key] = {**item, "sources": [{
                    "site_id": outcome.site_id, "runtime": outcome.runtime,
                    "detail_id": item["detail_id"],
                }]}
            else:
                source = {"site_id": outcome.site_id, "runtime": outcome.runtime,
                          "detail_id": item["detail_id"]}
                if source not in existing["sources"]:
                    existing["sources"].append(source)
                # Prefer a richer result without discarding multi-site provenance.
                for field in ("poster", "remarks", "year"):
                    if not existing.get(field) and item.get(field):
                        existing[field] = item[field]

    items = sorted(
        merged.values(),
        key=lambda item: (
            item.get("year") is None,
            -(len(item["sources"])),
            item["title"].casefold(),
        ),
    )
    return {
        "keyword": keyword.strip(),
        "page": page,
        "items": items,
        "providers": [{
            "site_id": outcome.site_id,
            "runtime": outcome.runtime,
            "status": outcome.status,
            "elapsed_ms": outcome.elapsed_ms,
            "count": len(outcome.items),
            **({"error": outcome.error} if outcome.error else {}),
        } for outcome in outcomes],
        "provider_count": len(outcomes),
        "success_count": sum(outcome.status == "success" for outcome in outcomes),
        "failed_count": sum(outcome.status != "success" for outcome in outcomes),
    }
