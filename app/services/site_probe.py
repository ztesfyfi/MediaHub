"""Independent L1/L2 probes for extracted HTTP site endpoints."""
import json
import logging
import time
from datetime import timedelta
import xml.etree.ElementTree as ET
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.models import SiteEndpoint, SiteEndpointCheck, utc_now
from app.services.remote_fetch import fetch_remote_config
from app.services.url_safety import UnsafeSourceUrl

logger = logging.getLogger("mediahub.site_probe")


def _search_url(url: str) -> str:
    parts = urlsplit(url)
    pairs = parse_qsl(parts.query, keep_blank_values=True)
    if not any(key.lower() == "ac" for key, _ in pairs):
        pairs.append(("ac", "list"))
    pairs = [(key, value) for key, value in pairs if key.lower() != "wd"]
    pairs.append(("wd", "test"))
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(pairs), ""))


def _json_has_records(value, depth: int = 0) -> bool:
    if depth > 6:
        return False
    if isinstance(value, list):
        return any(isinstance(row, dict) for row in value[:100])
    if isinstance(value, dict):
        for key, child in value.items():
            if str(key).lower() in {"list", "vod", "items", "records", "result"}:
                if isinstance(child, list) and any(isinstance(row, dict) for row in child[:100]):
                    return True
            if isinstance(child, (dict, list)) and _json_has_records(child, depth + 1):
                return True
    return False


def _has_records(content: str) -> bool:
    text = content.lstrip("\ufeff").strip()
    if not text:
        return False
    if text.startswith("<"):
        try:
            root = ET.fromstring(text)
        except ET.ParseError:
            return False
        return any(node.tag.lower() in {"video", "item", "vod"} for node in root.iter())
    try:
        return _json_has_records(json.loads(text))
    except (ValueError, TypeError):
        return False


def _is_empty_search_response(content: str) -> bool:
    """Recognize valid empty CMS search envelopes without calling them failures."""
    text = content.lstrip("\ufeff").strip()
    if not text:
        return False
    if text.startswith("<"):
        try:
            root = ET.fromstring(text)
        except ET.ParseError:
            return False
        root_name = root.tag.rsplit("}", 1)[-1].lower()
        record_tags = {"video", "item", "vod"}
        return root_name in {"rss", "list", "root"} and not any(
            node.tag.rsplit("}", 1)[-1].lower() in record_tags for node in root.iter()
        )
    try:
        document = json.loads(text)
    except (ValueError, TypeError):
        return False
    if not isinstance(document, dict):
        return isinstance(document, list) and not document
    for key in ("list", "vod", "items", "records", "result"):
        value = document.get(key)
        if isinstance(value, list) and not value:
            return True
        if isinstance(value, dict):
            for nested_key in ("list", "items", "records"):
                nested = value.get(nested_key)
                if isinstance(nested, list) and not nested:
                    return True
    return False


async def probe_site_endpoint(db: Session, site: SiteEndpoint, level: str = "L1") -> dict:
    if site.api_kind != "url":
        return {"status": "unsupported", "level": level, "message": "该节点需要对应 JAR/JS runtime，当前不执行第三方插件。"}
    started = time.monotonic()
    try:
        target = _search_url(site.api) if level == "L2" else site.api
        fetched = await fetch_remote_config(target)
        elapsed = int((time.monotonic() - started) * 1000)
        http_status = fetched.get("status_code")
        content = fetched.get("content", "")
        content_type = fetched.get("content_type")
        if http_status != 200:
            result = {"status": "fail", "level": level, "http_status": http_status,
                      "response_ms": elapsed, "content_type": content_type,
                      "message": f"HTTP 状态异常：{http_status}"}
        elif not content or not content.strip():
            result = {"status": "fail", "level": level, "http_status": http_status,
                      "response_ms": elapsed, "content_type": content_type, "message": "接口返回空内容"}
        elif level == "L2" and not _has_records(content):
            if _is_empty_search_response(content):
                result = {"status": "unknown", "level": level, "http_status": http_status,
                          "response_ms": elapsed, "content_type": content_type,
                          "message": "测试关键词没有命中内容；记为未知，不据此判定节点不可搜索"}
            else:
                result = {"status": "fail", "level": level, "http_status": http_status,
                          "response_ms": elapsed, "content_type": content_type,
                          "message": "接口响应结构无效，未识别到影视搜索结果"}
        elif level == "L1" and not (content.lstrip().startswith("{") or content.lstrip().startswith("[") or content.lstrip().startswith("<")):
            result = {"status": "fail", "level": level, "http_status": http_status,
                      "response_ms": elapsed, "content_type": content_type, "message": "HTTP 成功，但响应不是可识别的 JSON/XML"}
        else:
            result = {"status": "ok", "level": level, "http_status": http_status,
                      "response_ms": elapsed, "content_type": content_type, "message": "L2 搜索返回有效记录" if level == "L2" else "L1 接口可访问"}
    except (UnsafeSourceUrl, ValueError) as exc:
        result = {"status": "fail", "level": level, "http_status": None,
                  "response_ms": int((time.monotonic() - started) * 1000),
                  "content_type": None, "message": str(exc)[:400]}
    except Exception as exc:
        logger.exception("站点节点检测异常 site_id=%s level=%s", site.id, level)
        result = {"status": "fail", "level": level, "http_status": None,
                  "response_ms": int((time.monotonic() - started) * 1000),
                  "content_type": None, "message": f"检测异常：{str(exc)[:350]}"}

    now = utc_now()
    db.add(SiteEndpointCheck(
        site_id=site.id,
        level=level,
        status=result["status"],
        http_status=result.get("http_status"),
        response_ms=result.get("response_ms"),
        content_type=result.get("content_type"),
        message=result.get("message"),
        checked_at=now,
    ))
    site.last_check_level = level
    site.last_check_status = result["status"]
    site.last_http_status = result.get("http_status")
    site.last_response_ms = result.get("response_ms")
    site.last_error = None if result["status"] == "ok" else result.get("message", "")[:500]
    site.last_checked_at = now

    if result["status"] == "ok":
        site.last_success_at = now
        site.consecutive_failures = 0
        site.status = "healthy" if level == "L2" else "degraded"
    elif result["status"] == "unknown":
        # An empty search result is inconclusive, not evidence that a previously
        # healthy endpoint has stopped working. Preserve its last known state.
        pass
    elif result["status"] == "fail":
        if level == "L1":
            site.consecutive_failures += 1
            if site.consecutive_failures >= 3:
                site.status = "quarantined"
            elif site.status != "quarantined":
                site.status = "degraded"
        elif site.status != "quarantined":
            # L2 failure means reachable but search is not proven; do not count it
            # as a transport outage or permanently quarantine the endpoint.
            site.status = "degraded"
    db.commit()
    return {**result, "site_id": site.id, "node_status": site.status,
            "consecutive_failures": site.consecutive_failures}


async def probe_due_site_endpoints(db: Session, limit: int = 50) -> dict:
    """Retry failed nodes and refresh healthy nodes with bounded, status-based intervals."""
    now = utc_now()
    retry_after = now - timedelta(hours=1)
    refresh_after = now - timedelta(hours=24)
    due = or_(
        SiteEndpoint.status == "pending",
        (SiteEndpoint.status == "degraded") & (
            SiteEndpoint.last_checked_at.is_(None) | (SiteEndpoint.last_checked_at <= retry_after)
        ),
        (SiteEndpoint.status == "quarantined") & (
            SiteEndpoint.last_checked_at.is_(None) | (SiteEndpoint.last_checked_at <= refresh_after)
        ),
        (SiteEndpoint.status == "healthy") & (
            SiteEndpoint.last_checked_at.is_(None) | (SiteEndpoint.last_checked_at <= refresh_after)
        ),
    )
    sites = list(db.scalars(
        select(SiteEndpoint)
        .where(SiteEndpoint.api_kind == "url", due)
        .order_by(SiteEndpoint.last_checked_at.asc().nullsfirst(), SiteEndpoint.id.asc())
        .limit(max(1, min(limit, 200)))
    ).all())
    results = []
    for site in sites:
        l1 = await probe_site_endpoint(db, site, "L1")
        l2 = await probe_site_endpoint(db, site, "L2") if l1.get("status") == "ok" else None
        results.append({
            "site_id": site.id, "name": site.name, "l1": l1, "l2": l2,
            "final_status": site.status,
        })
    return {
        "processed": len(results),
        "l1_passed": sum(1 for item in results if item["l1"].get("status") == "ok"),
        "l2_passed": sum(1 for item in results if item["l2"] and item["l2"].get("status") == "ok"),
        "items": results,
    }
