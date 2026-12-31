"""Direct-URL CMS catalog search and playback-link extraction.

日常自用链路：对已采集的直连 CMS/XML 源（``cms_xml`` / ``cms_json`` 单站，
或 ``tvbox_config`` 清单内的直连站点）并发发起片名搜索，解析出可播放直链
（JSON 的 ``vod_play_url`` 或 XML 的 ``dl/dd``），合并去重后返回给前端点播。

所有外发请求都走 ``remote_fetch``，复用项目已有的 SSRF 边界（DNS 固定、
逐跳重定向校验、端口白名单、大小与超时限制），本模块不新增出站 HTTP 代码。
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
import xml.etree.ElementTree as ET
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import SiteEndpoint, Source, SourceSiteLink
from app.services.config_parser import preview_config
from app.services.remote_fetch import fetch_remote_config
from app.services.url_safety import UnsafeSourceUrl, validate_source_url

MAX_SITES = 50
SEARCH_CONCURRENCY = 6
SEARCH_TOTAL_TIMEOUT = 25.0
MAX_ITEMS_PER_SITE = 100
MAX_TOTAL_RESULTS = 300
# tvbox_config 站点清单的进程内缓存时长（秒）；单实例 NAS 足够。
_TVBOX_CACHE_TTL = 300.0

# XML 防护：与 config_parser 保持一致，避免深嵌套/实体膨胀类攻击。
MAX_XML_ELEMENTS = 10_000
MAX_XML_DEPTH = 100

_MOVIE_HINTS = ("movie", "电影")
_TV_HINTS = ("series", "tv", "剧", "综艺", "动漫", "纪录片", "真人秀", "番", "show")

_TVBOX_CACHE: dict[int, tuple[float, tuple[str, bool, str, str], list[dict[str, Any]]]] = {}
logger = logging.getLogger("mediahub.catalog_search")


def _text(value: Any, limit: int = 300) -> str | None:
    if value is None or isinstance(value, (dict, list)):
        return None
    text = str(value).strip()
    return text[:limit] or None


def _safe_http(value: Any) -> str | None:
    if not isinstance(value, str) or len(value) > 2048:
        return None
    value = value.strip()
    try:
        return validate_source_url(value)
    except (UnsafeSourceUrl, ValueError):
        return None


def _with_keyword(url: str, keyword: str) -> str:
    parts = urlsplit(url)
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    query["wd"] = keyword
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), ""))


def _media_type(label: Any) -> str:
    text = (str(label) if label is not None else "").lower()
    if any(hint in text for hint in _MOVIE_HINTS):
        return "movie"
    if any(hint in text for hint in _TV_HINTS):
        return "tv"
    return "unknown"


def _parse_play_lines(value: Any) -> list[dict[str, str]]:
    """解析 ``集名$地址#集名$地址`` 形式的播放串，返回 ``[{name, url}]``。

    以最后一个 http 开头的片段作为播放地址，前面的片段拼回集名，这样即使
    集名里含 ``$`` 也不会截断 URL。
    """
    if not isinstance(value, str):
        return []
    episodes: list[dict[str, str]] = []
    for part in value.split("#"):
        segments = [segment.strip() for segment in part.split("$")]
        url_start = -1
        for index in range(len(segments) - 1, -1, -1):
            if segments[index].startswith(("http://", "https://")):
                url_start = index
                break
        if url_start == -1:
            continue
        url = _safe_http(segments[url_start])
        if not url:
            continue
        name = "$".join(segments[:url_start]).strip() or "正片"
        episodes.append({"name": name[:60], "url": url})
    return episodes


def _xml_text(node: ET.Element, tag: str) -> str:
    for child in node:
        if child.tag.rsplit("}", 1)[-1].lower() == tag:
            return (child.text or "").strip()
    return ""


def _safe_xml_root(content: str) -> ET.Element | None:
    try:
        root = ET.fromstring(content)
    except ET.ParseError:
        return None
    element_count = 0
    max_depth = 0
    stack: list[tuple[ET.Element, int]] = [(root, 1)]
    while stack:
        node, depth = stack.pop()
        element_count += 1
        if element_count > MAX_XML_ELEMENTS:
            return None
        max_depth = max(max_depth, depth)
        if max_depth > MAX_XML_DEPTH:
            return None
        stack.extend((child, depth + 1) for child in node)
    return root


def _json_records(document: Any) -> list[dict[str, Any]]:
    if isinstance(document, list):
        return [item for item in document[:MAX_ITEMS_PER_SITE] if isinstance(item, dict)]
    if not isinstance(document, dict):
        return []
    for key in ("list", "data", "items", "records", "result", "vod"):
        value = document.get(key)
        if isinstance(value, list):
            return [item for item in value[:MAX_ITEMS_PER_SITE] if isinstance(item, dict)]
        if isinstance(value, dict):
            inner = value.get("list") or value.get("items") or value.get("records")
            if isinstance(inner, list):
                return [item for item in inner[:MAX_ITEMS_PER_SITE] if isinstance(item, dict)]
    return []


def _year(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if 1800 <= value <= 2200 else None
    if isinstance(value, str):
        try:
            parsed = int(value.strip())
        except (TypeError, ValueError):
            return None
        return parsed if 1800 <= parsed <= 2200 else None
    return None


def _item_from_json(raw: dict[str, Any]) -> dict[str, Any] | None:
    title = _text(raw.get("vod_name") or raw.get("name") or raw.get("title"))
    detail_id = _text(raw.get("vod_id") or raw.get("id"), 200)
    if not title or not detail_id:
        return None
    play = raw.get("vod_play_url") or raw.get("play_url") or raw.get("vod_play_list")
    return {
        "detail_id": detail_id,
        "title": title,
        "year": _year(raw.get("vod_year") or raw.get("year")),
        "media_type": _media_type(raw.get("type_name") or raw.get("type")),
        "remarks": _text(raw.get("vod_remarks") or raw.get("remarks") or raw.get("note"), 200),
        "poster": _safe_http(raw.get("vod_pic") or raw.get("pic") or raw.get("poster")),
        "episodes": _parse_play_lines(play),
    }


def _item_from_xml(node: ET.Element) -> dict[str, Any] | None:
    title = _xml_text(node, "name") or _xml_text(node, "title")
    detail_id = _xml_text(node, "id")
    if not title or not detail_id:
        return None
    episodes: list[dict[str, str]] = []
    for dl in node.iter():
        if dl.tag.rsplit("}", 1)[-1].lower() != "dl":
            continue
        for dd in dl:
            if dd.tag.rsplit("}", 1)[-1].lower() != "dd":
                continue
            episodes.extend(_parse_play_lines(dd.text))
    return {
        "detail_id": detail_id,
        "title": title,
        "year": _year(_xml_text(node, "year")),
        "media_type": _media_type(_xml_text(node, "type") or _xml_text(node, "ty")),
        "remarks": _text(_xml_text(node, "note") or _xml_text(node, "remarks"), 200),
        "poster": _safe_http(_xml_text(node, "pic") or _xml_text(node, "poster")),
        "episodes": episodes,
    }


def _parse_results(content: str) -> list[dict[str, Any]]:
    text = content.lstrip("\ufeff").strip()
    if not text:
        return []
    if text.startswith("<?xml") or text.startswith("<rss") or text.startswith("<list"):
        root = _safe_xml_root(text)
        if root is None:
            return []
        items: list[dict[str, Any]] = []
        for node in root.iter():
            tag = node.tag.rsplit("}", 1)[-1].lower()
            if tag not in {"video", "item"}:
                continue
            item = _item_from_xml(node)
            if item:
                items.append(item)
            if len(items) >= MAX_ITEMS_PER_SITE:
                break
        return items
    try:
        document = json.loads(text)
    except (ValueError, TypeError):
        return []
    return [item for raw in _json_records(document) if (item := _item_from_json(raw))]


def _direct_sites(source: Source) -> list[dict[str, Any]]:
    if source.source_type not in {"cms_xml", "cms_json"}:
        return []
    return [{
        "source_id": source.id,
        "source_name": source.name,
        "site_name": source.name,
        "api": source.url,
        "priority": source.quality_score or 0,
    }]


async def _tvbox_sites(source: Source) -> list[dict[str, Any]]:
    if source.source_type != "tvbox_config":
        return []
    now = time.monotonic()
    signature = (
        source.url,
        bool(source.enabled),
        source.status,
        source.updated_at.isoformat() if source.updated_at else "",
    )
    cached = _TVBOX_CACHE.get(source.id)
    if cached and cached[1] == signature and now - cached[0] < _TVBOX_CACHE_TTL:
        return cached[2]
    if len(_TVBOX_CACHE) > 1000:
        expired = [
            source_id for source_id, entry in _TVBOX_CACHE.items()
            if now - entry[0] >= _TVBOX_CACHE_TTL
        ]
        for source_id in expired:
            _TVBOX_CACHE.pop(source_id, None)
    try:
        fetched = await fetch_remote_config(source.url)
        preview = preview_config(fetched.get("content", ""), filename=fetched.get("final_url"))
    except (UnsafeSourceUrl, ValueError):
        return []
    sites: list[dict[str, Any]] = []
    for site in preview.get("sites", []):
        if site.get("api_kind") != "url":
            continue
        if site.get("type", -1) not in (0, 1):
            continue
        if site.get("searchable") is False:
            continue
        api = site.get("api")
        if api:
            sites.append({
                "source_id": source.id,
                "source_name": source.name,
                "site_name": site.get("name") or source.name,
                "api": api,
                "priority": source.quality_score or 0,
            })
    _TVBOX_CACHE[source.id] = (now, signature, sites)
    return sites


async def expand_searchable_sites(db: Session) -> list[dict[str, Any]]:
    """优先使用 L2 健康节点；旧版单站 CMS 来源仅作兼容兜底。"""
    endpoint_rows = db.execute(
        select(SiteEndpoint, Source)
        .join(SourceSiteLink, SourceSiteLink.site_id == SiteEndpoint.id)
        .join(Source, Source.id == SourceSiteLink.source_id)
        .where(
            SiteEndpoint.status == "healthy",
            SiteEndpoint.api_kind == "url",
            SiteEndpoint.searchable.is_(True),
            SiteEndpoint.site_type.in_((0, 1)),
            Source.enabled.is_(True),
            Source.status.in_(("active", "candidate")),
        )
        .order_by(Source.quality_score.desc().nullslast(), Source.id.asc(), SiteEndpoint.id.asc())
    ).all()

    sites: list[dict[str, Any]] = []
    seen_endpoints: set[int] = set()
    for endpoint, source in endpoint_rows:
        if endpoint.id in seen_endpoints:
            continue
        seen_endpoints.add(endpoint.id)
        sites.append({
            "source_id": source.id,
            "source_name": source.name,
            "site_name": endpoint.name,
            "api": endpoint.api,
            "priority": source.quality_score or 0,
        })

    # Direct single-endpoint CMS sources have no extracted child rows. They
    # remain a compatibility fallback, but TVBox config sources are not expanded
    # around an unhealthy or already-extracted node pool.
    fallback_types = ("cms_xml", "cms_json") if endpoint_rows else (
        "cms_xml", "cms_json", "tvbox_config"
    )
    fallback_statuses = ("active",) if endpoint_rows else ("active", "candidate")
    rows = list(db.scalars(
        select(Source)
        .where(
            Source.enabled.is_(True),
            Source.status.in_(fallback_statuses),
            Source.source_type.in_(fallback_types),
            ~Source.id.in_(select(SourceSiteLink.source_id)),
        )
        .order_by(Source.quality_score.desc().nullslast(), Source.id.asc())
    ).all())
    for source in rows:
        if source.source_type == "tvbox_config":
            sites.extend(await _tvbox_sites(source))
        else:
            sites.extend(_direct_sites(source))

    seen: set[str] = set()
    unique: list[dict[str, Any]] = []
    for site in sites:
        if site["api"] in seen:
            continue
        seen.add(site["api"])
        unique.append(site)
    return unique[:MAX_SITES]

async def _search_site(site: dict[str, Any], keyword: str) -> list[dict[str, Any]]:
    fetched = await fetch_remote_config(_with_keyword(site["api"], keyword))
    items = _parse_results(fetched.get("content", ""))
    for item in items:
        item["source_id"] = site["source_id"]
        item["source_name"] = site["source_name"]
        item["site_name"] = site["site_name"]
    return items


def _merge_key(item: dict[str, Any]) -> tuple[str, str, int | None]:
    title = re.sub(r"[\W_]+", "", item["title"].casefold())
    return title, item.get("media_type", "unknown").casefold(), item.get("year")


async def search_catalog(
    db: Session, keyword: str, page: int, media_type: str
) -> dict[str, Any]:
    started = time.monotonic()
    try:
        sites = await asyncio.wait_for(
            expand_searchable_sites(db), timeout=SEARCH_TOTAL_TIMEOUT
        )
    except asyncio.TimeoutError:
        message = f"搜索准备超过 {SEARCH_TOTAL_TIMEOUT:.0f} 秒，已取消未完成的配置读取"
        return {
            "keyword": keyword, "page": page, "media_type": media_type,
            "site_count": 0, "success_count": 0, "failed_count": 1,
            "result_count": 0, "results": [],
            "failures": [{"source_name": "配置展开", "site_name": "节点池", "error": message}],
            "message": message,
        }
    remaining_timeout = max(0.01, SEARCH_TOTAL_TIMEOUT - (time.monotonic() - started))
    semaphore = asyncio.Semaphore(SEARCH_CONCURRENCY)

    async def run_one(site: dict[str, Any]) -> dict[str, Any]:
        try:
            async with semaphore:
                items = await _search_site(site, keyword)
            return {"ok": True, "site": site, "items": items}
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # 单站失败不影响其它站点
            logger.exception(
                "直连站点搜索失败 source_id=%s site=%s",
                site.get("source_id"), site.get("site_name"),
            )
            return {"ok": False, "site": site, "error": str(exc)[:200]}

    search_tasks = [asyncio.create_task(run_one(site)) for site in sites]
    if search_tasks:
        try:
            done, pending = await asyncio.wait(search_tasks, timeout=remaining_timeout)
        except asyncio.CancelledError:
            for task in search_tasks:
                task.cancel()
            await asyncio.gather(*search_tasks, return_exceptions=True)
            raise
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        outcomes = []
        for task, site in zip(search_tasks, sites):
            if task in done and not task.cancelled():
                outcomes.append(task.result())
            else:
                outcomes.append({
                    "ok": False, "site": site,
                    "error": f"整次搜索超过 {SEARCH_TOTAL_TIMEOUT:.0f} 秒，已取消未完成站点",
                })
    else:
        outcomes = []
    merged: dict[tuple[str, str, int | None], dict[str, Any]] = {}
    failures: list[dict[str, str]] = []
    for outcome in outcomes:
        if not outcome["ok"]:
            failures.append({
                "source_name": outcome["site"]["source_name"],
                "site_name": outcome["site"]["site_name"],
                "error": outcome["error"],
            })
            continue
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
                "source_id": item["source_id"],
                "source_name": item["source_name"],
                "site_name": item["site_name"],
                "detail_id": item["detail_id"],
                "episodes": item["episodes"],
            })

    # 缺少年份的条目归并到同标题、同类型且有年份的条目，避免同名影片被拆成多条。
    for key in [key for key in merged if key[2] is None]:
        title_key, media_type, _ = key
        candidates = [
            other for other in merged
            if other[0] == title_key and other[1] == media_type and other[2] is not None
        ]
        if not candidates:
            continue
        target_key = min(candidates, key=lambda other: other[2] or 0)
        target = merged[target_key]
        source = merged.pop(key)
        if not target["poster"] and source["poster"]:
            target["poster"] = source["poster"]
        if not target["remarks"] and source["remarks"]:
            target["remarks"] = source["remarks"]
        target["sources"].extend(source["sources"])

    results = [value for value in merged.values()]
    if media_type != "all":
        results = [item for item in results if item["media_type"] in {media_type, "unknown"}]
    results.sort(key=lambda item: (-len(item["sources"]), item["title"].casefold()))
    results = results[:MAX_TOTAL_RESULTS]

    return {
        "keyword": keyword,
        "page": page,
        "media_type": media_type,
        "site_count": len(sites),
        "success_count": sum(1 for outcome in outcomes if outcome["ok"]),
        "failed_count": len(failures),
        "result_count": len(results),
        "results": results,
        "failures": failures,
        "message": (
            "暂无已启用且可达的直连资源站，请先在管理中心导入并检测来源。"
            if not sites else "搜索完成；单个资源站失败不影响其它站点。"
        ),
    }
