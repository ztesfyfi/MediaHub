"""Source availability probing.

Level 1: safe fetch + format detection (connectivity, HTTP status, latency).
Level 2: everything in L1 plus a search-capability check.

All network access goes through fetch_remote_config, which already enforces
the project's SSRF boundary (DNS pinning, per-hop redirect validation, port
whitelist, size/time limits). This module deliberately adds no new outbound
HTTP code so the boundary stays in one place.
"""
import asyncio
import json
import time
import xml.etree.ElementTree as ET
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from app.services.config_parser import preview_config
from app.services.remote_fetch import fetch_remote_config
from app.services.url_safety import UnsafeSourceUrl

LEVEL_BASIC = "L1"
LEVEL_DEEP = "L2"


def _with_search_param(url: str) -> str:
    parts = urlsplit(url)
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    query["wd"] = "test"
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), ""))


def _has_records(value: Any, depth: int = 0) -> bool:
    if depth > 5:
        return False
    if isinstance(value, list):
        return bool(value) and any(isinstance(item, dict) for item in value[:50])
    if isinstance(value, dict):
        for key, child in value.items():
            if str(key).lower() in {"list", "vod", "items", "records", "result"}:
                if isinstance(child, list) and child and any(isinstance(item, dict) for item in child[:50]):
                    return True
            if isinstance(child, (dict, list)) and _has_records(child, depth + 1):
                return True
    return False


def _xml_has_items(content: str) -> bool:
    """Return True when an XML search result contains at least one list item."""
    try:
        root = ET.fromstring(content)
    except ET.ParseError:
        return False
    for node in root.iter():
        if node.tag.lower() in {"video", "item", "ty"}:
            return True
    return False


async def _probe_single_site_search(final_url: str) -> bool:
    """Return True when a single site endpoint returns a non-empty result list."""
    try:
        fetched = await fetch_remote_config(_with_search_param(final_url))
    except (UnsafeSourceUrl, ValueError):
        return False
    content = fetched.get("content", "").lstrip("\ufeff").strip()
    if not content:
        return False
    if content.startswith("<?xml") or content.startswith("<rss") or content.startswith("<list"):
        return _xml_has_items(content)
    try:
        document = json.loads(content)
    except (ValueError, TypeError):
        return False
    return _has_records(document)


_TVBOX_SAMPLE_LIMIT = 5


def _searchable_site_candidates(sites: list[dict[str, Any]]) -> list[str]:
    """Collect direct-URL CMS sites (type 0/1) that claim search support."""
    candidates: list[str] = []
    for site in sites:
        if site.get("api_kind") != "url":
            continue
        if site.get("type", -1) not in (0, 1):
            continue
        if site.get("searchable") is False:
            continue
        api = site.get("api")
        if api:
            candidates.append(api)
    return candidates


async def _probe_tvbox_search(sites: list[dict[str, Any]]) -> bool | None:
    """Sample up to a few direct-URL CMS sites to prove search actually works.

    Spider/JAR sites and plugin-id entries cannot be probed without executing
    third-party code, so they are excluded. Returns None when nothing can be
    sampled (search stays unverified), True when any sampled site returns
    results, and False when every sampled site fails.
    """
    candidates = _searchable_site_candidates(sites)
    if not candidates:
        return None
    outcomes = await asyncio.gather(
        *(_probe_single_site_search(api) for api in candidates[:_TVBOX_SAMPLE_LIMIT]),
        return_exceptions=True,
    )
    return any(outcome is True for outcome in outcomes)


async def _probe_search(final_url: str, sites: list[dict[str, Any]] | None = None) -> bool | None:
    """Return True when the source can answer a search query.

    A TVBox config only lists providers; it does not prove search. For such
    configs we sample the first few direct-URL CMS sites instead.
    """
    if sites:
        return await _probe_tvbox_search(sites)
    return await _probe_single_site_search(final_url)


async def probe_source(url: str, level: str = LEVEL_BASIC, source_id: int | None = None) -> dict[str, Any]:
    """Probe a source URL and return a structured assessment.

    Returns a dict with keys: status, level, http_status, response_ms, message,
    detected_format, detected_type, site_count, searchable (L2 only).
    """
    started = time.monotonic()
    result: dict[str, Any] = {
        "status": "fail",
        "level": level,
        "http_status": None,
        "response_ms": 0,
        "message": "",
        "detected_format": None,
        "detected_type": None,
        "site_count": 0,
    }
    try:
        fetched = await fetch_remote_config(url)
    except (UnsafeSourceUrl, ValueError) as exc:
        if source_id is not None:
            from app.services.source_cache import mark_source_cache_failure
            mark_source_cache_failure(source_id, str(exc))
        result["message"] = str(exc)[:400]
        result["response_ms"] = int((time.monotonic() - started) * 1000)
        return result

    result["http_status"] = fetched.get("status_code")
    result["response_ms"] = int((time.monotonic() - started) * 1000)
    preview = preview_config(fetched.get("content", ""), filename=fetched.get("final_url"))
    result["detected_format"] = preview.get("detected_format")
    result["detected_type"] = preview.get("detected_type")
    result["site_count"] = preview.get("site_count", 0)
    if source_id is not None:
        if not preview.get("parse_error") and preview.get("detected_type") != "unknown":
            try:
                from app.services.source_cache import store_source_cache
                cache_info = store_source_cache(source_id, fetched)
                result["cache_sha256"] = cache_info["sha256"]
                result["cache_size"] = cache_info["content_length"]
            except Exception as cache_exc:  # noqa: BLE001 - cache failure must not invalidate a successful remote probe
                result["cache_error"] = type(cache_exc).__name__
        else:
            from app.services.source_cache import mark_source_cache_failure
            mark_source_cache_failure(source_id, "远端返回内容无法识别为有效配置", status="warn")
    from app.services.quality import fingerprint_config_sites
    result["content_fingerprint"] = fingerprint_config_sites(preview.get("sites", []))

    if preview.get("parse_error"):
        result["status"] = "warn"
        result["message"] = preview["parse_error"][:400]
    elif preview.get("detected_type") == "unknown":
        result["status"] = "warn"
        result["message"] = "可访问但未识别为已知配置格式"
    else:
        result["status"] = "ok"
        result["message"] = "可访问且配置格式有效"

    if level == LEVEL_DEEP:
        result["searchable"] = await _probe_search(
            fetched.get("final_url", url), preview.get("sites")
        )
    return result
