"""Source availability probing.

Level 1: safe fetch + format detection (connectivity, HTTP status, latency).
Level 2: everything in L1 plus a search-capability check.

All network access goes through fetch_remote_config, which already enforces
the project's SSRF boundary (DNS pinning, per-hop redirect validation, port
whitelist, size/time limits). This module deliberately adds no new outbound
HTTP code so the boundary stays in one place.
"""
import time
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


async def _probe_search(final_url: str) -> bool:
    """Return True when the endpoint returns a non-empty list for a search query."""
    try:
        fetched = await fetch_remote_config(_with_search_param(final_url))
    except (UnsafeSourceUrl, ValueError):
        return False
    preview = preview_config(fetched.get("content", ""), filename=fetched.get("final_url"))
    if preview.get("site_count", 0) > 0:
        return True
    if preview.get("detected_format") in {"json", "xml"}:
        return not preview.get("parse_error")
    return False


async def probe_source(url: str, level: str = LEVEL_BASIC) -> dict[str, Any]:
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
        result["message"] = str(exc)[:400]
        result["response_ms"] = int((time.monotonic() - started) * 1000)
        return result

    result["http_status"] = fetched.get("status_code")
    result["response_ms"] = int((time.monotonic() - started) * 1000)
    preview = preview_config(fetched.get("content", ""), filename=fetched.get("final_url"))
    result["detected_format"] = preview.get("detected_format")
    result["detected_type"] = preview.get("detected_type")
    result["site_count"] = preview.get("site_count", 0)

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
        result["searchable"] = await _probe_search(fetched.get("final_url", url))
    return result
