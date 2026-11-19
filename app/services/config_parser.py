import json
import re
import xml.etree.ElementTree as ET
from typing import Any

import yaml

from app.services.url_safety import UnsafeSourceUrl, validate_source_url

MAX_CONFIG_BYTES = 1_000_000
URL_PATTERN = re.compile(r'https?://[^\s<>]+', re.IGNORECASE)


def _clean_text(value: Any, limit: int = 300) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text[:limit] or None


def _site_from_mapping(item: dict[str, Any], index: int) -> dict[str, Any] | None:
    api = item.get("api") or item.get("url") or item.get("source")
    if not isinstance(api, str):
        return None
    try:
        safe_api = validate_source_url(api)
    except UnsafeSourceUrl:
        return None

    raw_type = item.get("type", item.get("site_type", 0))
    try:
        site_type = int(raw_type)
    except (TypeError, ValueError):
        site_type = -1

    return {
        "key": _clean_text(item.get("key") or item.get("id") or f"site-{index}", 120),
        "name": _clean_text(item.get("name") or item.get("title") or f"未命名站点 {index}", 200),
        "api": safe_api,
        "type": site_type,
        "searchable": bool(item.get("searchable", True)),
        "quickSearch": bool(item.get("quickSearch", item.get("quick_search", True))),
        "filterable": bool(item.get("filterable", True)),
        "jar_present": bool(item.get("jar")),
        "ext_present": bool(item.get("ext")),
        "raw_type": _clean_text(raw_type, 40),
    }


def _extract_sites(document: Any) -> list[dict[str, Any]]:
    if not isinstance(document, dict):
        return []
    candidates = document.get("sites")
    if not isinstance(candidates, list):
        return []
    result: list[dict[str, Any]] = []
    for index, item in enumerate(candidates, start=1):
        if isinstance(item, dict):
            site = _site_from_mapping(item, index)
            if site:
                result.append(site)
    return result


def preview_config(content: str, filename: str | None = None) -> dict[str, Any]:
    """Parse configuration text without fetching URLs or executing code."""
    if not content.strip():
        raise ValueError("配置内容不能为空")
    if len(content.encode("utf-8")) > MAX_CONFIG_BYTES:
        raise ValueError("配置内容超过 1 MB 限制")

    text = content.lstrip("\ufeff").strip()
    suffix = (filename or "").lower().rsplit(".", 1)[-1] if "." in (filename or "") else ""
    document: Any = None
    detected_format = "unknown"
    parse_error: str | None = None

    if suffix == "xml" or text.startswith("<?xml") or text.startswith("<rss"):
        try:
            root = ET.fromstring(text)
            detected_format = "xml"
            document = {"xml_root": root.tag}
        except ET.ParseError as exc:
            parse_error = f"XML 解析失败：{exc}"
    else:
        try:
            document = json.loads(text)
            detected_format = "json"
        except json.JSONDecodeError:
            try:
                document = yaml.safe_load(text)
                if isinstance(document, (dict, list)):
                    detected_format = "yaml"
            except yaml.YAMLError:
                document = None

    sites = _extract_sites(document)
    if sites:
        kind = "tvbox_config"
    elif detected_format == "xml":
        kind = "cms_xml"
    elif detected_format == "json" and isinstance(document, dict) and ("api" in document or "data" in document):
        kind = "cms_json"
    elif detected_format == "yaml" and isinstance(document, dict):
        kind = "yaml_config"
    else:
        kind = "unknown"

    raw_urls: list[str] = []
    seen: set[str] = set()
    for match in URL_PATTERN.findall(text):
        candidate = match.rstrip("\"'.,);]")
        try:
            candidate = validate_source_url(candidate)
        except UnsafeSourceUrl:
            continue
        if candidate not in seen:
            seen.add(candidate)
            raw_urls.append(candidate)
        if len(raw_urls) >= 100:
            break

    return {
        "detected_format": detected_format,
        "detected_type": kind,
        "site_count": len(sites),
        "sites": sites[:500],
        "discovered_urls": raw_urls,
        "parse_error": parse_error,
        "executable_content_ignored": True,
        "message": "仅解析结构和公开 URL，不会请求远程地址，也不会执行 JAR、JS 或 ext 脚本。",
    }
