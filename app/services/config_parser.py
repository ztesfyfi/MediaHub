import hashlib
import json
import re
import xml.etree.ElementTree as ET
from typing import Any

import yaml

from app.services.url_safety import UnsafeSourceUrl, validate_source_url

MAX_CONFIG_BYTES = 1_000_000
URL_PATTERN = re.compile(r"https?://[^\s<>]+", re.IGNORECASE)
MAX_ITEMS = 500
# XML 防护：限制元素总数与嵌套深度，避免深嵌套/实体膨胀类攻击耗尽资源。
MAX_XML_ELEMENTS = 10_000
MAX_XML_DEPTH = 100


def _clean_text(value: Any, limit: int = 300) -> str | None:
    if value is None or isinstance(value, (dict, list)):
        return None
    text = str(value).strip()
    return text[:limit] or None


def _safe_url(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        return validate_source_url(value)
    except UnsafeSourceUrl:
        return None


def _safe_ext(value: Any) -> dict[str, Any] | str | None:
    if isinstance(value, str):
        safe = _safe_url(value)
        return {"kind": "url", "url": safe} if safe else {"kind": "text", "value": value[:500]}
    if isinstance(value, dict):
        result: dict[str, Any] = {}
        for key, item in list(value.items())[:30]:
            name = _clean_text(key, 80)
            if not name:
                continue
            if isinstance(item, str) and item.startswith(("http://", "https://")):
                result[name] = {"kind": "url", "url": _safe_url(item)}
            elif isinstance(item, (str, int, float, bool)) or item is None:
                result[name] = item if not isinstance(item, str) else item[:500]
            else:
                result[name] = {"kind": "nested", "ignored": True}
        return result
    return None


def _site_from_mapping(item: dict[str, Any], index: int) -> dict[str, Any] | None:
    api = item.get("api") or item.get("url") or item.get("source")
    if not isinstance(api, str) or not api.strip():
        return None
    api = api.strip()
    api_kind = "plugin" if re.fullmatch(r"[A-Za-z0-9_.:-]{2,180}", api) and "://" not in api else "url"
    safe_api = _safe_url(api) if api_kind == "url" else api[:180]
    if api_kind == "url" and not safe_api:
        return None
    raw_type = item.get("type", item.get("site_type", 0))
    try:
        site_type = int(raw_type)
    except (TypeError, ValueError):
        site_type = -1
    ext = _safe_ext(item.get("ext"))
    return {
        "key": _clean_text(item.get("key") or item.get("id") or f"site-{index}", 120),
        "name": _clean_text(item.get("name") or item.get("title") or f"未命名站点 {index}", 200),
        "api": safe_api,
        "api_kind": api_kind,
        "type": site_type,
        "searchable": bool(item.get("searchable", True)),
        "quickSearch": bool(item.get("quickSearch", item.get("quick_search", True))),
        "filterable": bool(item.get("filterable", True)),
        "changeable": bool(item.get("changeable", True)),
        "jar_present": bool(item.get("jar")),
        "jar": _safe_ext(item.get("jar")),
        "ext_present": bool(item.get("ext")),
        "ext": ext,
        "style": item.get("style") if isinstance(item.get("style"), dict) else None,
        "timeout": item.get("timeout") if isinstance(item.get("timeout"), (int, float)) else None,
        "raw_type": _clean_text(raw_type, 40),
    }


def _list_records(document: dict[str, Any], key: str, limit: int = MAX_ITEMS) -> list[dict[str, Any]]:
    value = document.get(key)
    if not isinstance(value, list):
        return []
    return [dict(item) for item in value[:limit] if isinstance(item, dict)]


def preview_config(content: str, filename: str | None = None) -> dict[str, Any]:
    """Parse configuration text without fetching URLs or executing supplied code."""
    if not content.strip():
        raise ValueError("配置内容不能为空")
    encoded = content.encode("utf-8")
    if len(encoded) > MAX_CONFIG_BYTES:
        raise ValueError("配置内容超过 1 MB 限制")

    text = content.lstrip("\ufeff").strip()
    suffix = (filename or "").lower().rsplit(".", 1)[-1] if "." in (filename or "") else ""
    document: Any = None
    detected_format = "unknown"
    parse_error: str | None = None
    if suffix == "xml" or text.startswith("<?xml") or text.startswith("<rss"):
        try:
            root = ET.fromstring(text)
            # 统计元素数量与最大深度，超限则拒绝，防止恶意 XML 消耗资源。
            element_count = 0
            max_depth = 0
            stack: list[tuple[ET.Element, int]] = [(root, 1)]
            while stack:
                node, depth = stack.pop()
                element_count += 1
                if element_count > MAX_XML_ELEMENTS:
                    raise ValueError("XML 元素数量超过限制")
                max_depth = max(max_depth, depth)
                if max_depth > MAX_XML_DEPTH:
                    raise ValueError("XML 嵌套深度超过限制")
                stack.extend((child, depth + 1) for child in node)
            detected_format = "xml"
            document = {"xml_root": root.tag}
        except ET.ParseError as exc:
            parse_error = f"XML 解析失败：{exc}"
        except ValueError as exc:
            parse_error = f"XML 已拒绝：{exc}"
    else:
        try:
            document = json.loads(text)
            detected_format = "json"
        except json.JSONDecodeError:
            try:
                document = yaml.safe_load(text)
                if isinstance(document, (dict, list)):
                    detected_format = "yaml"
            except yaml.YAMLError as exc:
                parse_error = f"JSON/YAML 解析失败：{exc}"

    is_mapping = isinstance(document, dict)
    sites_raw = _list_records(document, "sites") if is_mapping else []
    sites = [site for i, item in enumerate(sites_raw, 1) if (site := _site_from_mapping(item, i))]
    section_names = ("parses", "doh", "rules", "lives", "headers")
    records = {key: _list_records(document, key) for key in section_names} if is_mapping else {key: [] for key in section_names}

    discovered: list[str] = []
    seen: set[str] = set()
    for match in URL_PATTERN.findall(text):
        candidate = match.rstrip(chr(34) + chr(39) + ".,);]")
        safe = _safe_url(candidate)
        if safe and safe not in seen:
            seen.add(safe)
            discovered.append(safe)
        if len(discovered) >= 200:
            break

    spider = document.get("spider") if is_mapping else None
    spider_info = None
    if isinstance(spider, str):
        parts = spider.split(";")
        spider_info = {
            "present": True,
            "reference": parts[0][:1000],
            "checksum_type": parts[1][:20] if len(parts) > 1 else None,
            "checksum_present": len(parts) > 2,
            "executable": True,
            "executed": False,
        }

    top_fields = sorted(str(key) for key in document.keys()) if is_mapping else []
    if sites:
        kind = "tvbox_config"
    elif detected_format == "xml":
        kind = "cms_xml"
    elif detected_format == "json" and is_mapping and ("api" in document or "data" in document):
        kind = "cms_json"
    elif detected_format == "yaml" and is_mapping:
        kind = "yaml_config"
    else:
        kind = "unknown"

    return {
        "detected_format": detected_format,
        "detected_type": kind,
        "content_sha256": hashlib.sha256(encoded).hexdigest(),
        "top_level_fields": top_fields,
        "site_count": len(sites),
        "sites": sites,
        "sections": {key: {"count": len(value), "items": value} for key, value in records.items()},
        "section_counts": {key: len(value) for key, value in records.items()},
        "spider": spider_info,
        "wallpaper": _safe_url(document.get("wallpaper")) if is_mapping else None,
        "logo": _safe_url(document.get("logo")) if is_mapping else None,
        "ads": [str(item)[:255] for item in (document.get("ads", [])[:200] if is_mapping and isinstance(document.get("ads"), list) else [])],
        "discovered_urls": discovered,
        "parse_error": parse_error,
        "executable_content_ignored": True,
        "message": "已解析 TVBox 配置结构；JAR、Spider、JS、脚本和 ext 仅记录元数据，不会下载或执行。",
    }
