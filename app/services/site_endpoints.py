"""Extract and deduplicate individual site endpoints from imported TVBox configs.

This layer never executes JAR/JS/Spider code. It only stores provider metadata and
safe direct HTTP API URLs for later isolated probing.
"""
import hashlib
from datetime import datetime, timezone
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import SiteEndpoint, Source, SourceSiteLink
from app.services.config_parser import preview_config
from app.services.url_safety import UnsafeSourceUrl, validate_source_url


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _canonical_api(api: str, api_kind: str) -> str:
    if api_kind != "url":
        return api.strip().casefold()
    safe = validate_source_url(api)
    parts = urlsplit(safe)
    host = (parts.hostname or "").lower()
    port = parts.port
    netloc = host
    if port and not ((parts.scheme.lower() == "http" and port == 80) or (parts.scheme.lower() == "https" and port == 443)):
        netloc = f"{host}:{port}"
    path = parts.path.rstrip("/") or "/"
    query = urlencode(sorted(parse_qsl(parts.query, keep_blank_values=True)), doseq=True)
    return urlunsplit((parts.scheme.lower(), netloc, path, query, ""))


def _identity(site: dict) -> tuple[str, str]:
    canonical = _canonical_api(site["api"], site["api_kind"])
    material = f'{site["api_kind"]}|{site.get("type", -1)}|{canonical}'
    return hashlib.sha256(material.encode("utf-8")).hexdigest(), canonical


def extract_sites_from_config(db: Session, source: Source, content: str) -> dict:
    preview = preview_config(content, filename=source.url)
    extracted = 0
    linked = 0
    invalid = 0
    for item in preview.get("sites", []):
        try:
            identity_key, canonical_api = _identity(item)
        except (UnsafeSourceUrl, ValueError):
            invalid += 1
            continue

        site = db.scalar(select(SiteEndpoint).where(SiteEndpoint.identity_key == identity_key))
        metadata = {
            "jar_present": bool(item.get("jar_present")),
            "jar": item.get("jar"),
            "ext_present": bool(item.get("ext_present")),
            "ext": item.get("ext"),
            "changeable": bool(item.get("changeable", True)),
            "raw_type": item.get("raw_type"),
            "first_source_type": source.source_type,
        }
        if site is None:
            site = SiteEndpoint(
                identity_key=identity_key,
                name=item.get("name") or "未命名站点",
                site_key=item.get("key"),
                api=canonical_api,
                api_kind=item["api_kind"],
                site_type=int(item.get("type", -1)),
                searchable=bool(item.get("searchable", True)),
                quick_search=bool(item.get("quickSearch", True)),
                filterable=bool(item.get("filterable", True)),
                metadata_json=metadata,
                status="pending" if item["api_kind"] == "url" else "unsupported",
            )
            db.add(site)
            db.flush()
            extracted += 1
        else:
            # Keep the first non-empty display name and merge safe metadata without
            # overwriting endpoint check state or operator-controlled status.
            if (not site.name or site.name.startswith("未命名")) and item.get("name"):
                site.name = item["name"]
            site.metadata_json = {**(site.metadata_json or {}), **metadata}

        link = db.scalar(
            select(SourceSiteLink).where(
                SourceSiteLink.source_id == source.id,
                SourceSiteLink.site_id == site.id,
            )
        )
        if link is None:
            db.add(SourceSiteLink(
                source_id=source.id,
                site_id=site.id,
                source_site_key=item.get("key"),
                source_site_name=item.get("name"),
                first_seen_at=_utcnow(),
                last_seen_at=_utcnow(),
            ))
            linked += 1
        else:
            link.last_seen_at = _utcnow()
            link.source_site_key = item.get("key")
            link.source_site_name = item.get("name")

    source.source_metadata = {
        **(source.source_metadata or {}),
        "site_extraction": {
            "last_extracted_at": _utcnow().isoformat(),
            "parsed_sites": len(preview.get("sites", [])),
            "new_nodes": extracted,
            "new_source_links": linked,
            "invalid_nodes": invalid,
        },
    }
    db.commit()
    return {
        "source_id": source.id,
        "detected_type": preview.get("detected_type"),
        "parsed_sites": len(preview.get("sites", [])),
        "new_nodes": extracted,
        "new_source_links": linked,
        "invalid_nodes": invalid,
    }
