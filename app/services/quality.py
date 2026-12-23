"""Explainable source scoring; scores are based only on observed probe data."""
from typing import Any

def score_source(result: dict[str, Any]) -> tuple[int, str]:
    """Score a source from measured availability, format, content, speed and L2 search.

    Missing L2 data is deliberately not treated as a pass. A source must complete
    an L2 probe to enter the preferred tier; promotion to active remains manual.
    """
    score = 0
    if result.get("status") == "ok":
        score += 25
    elif result.get("status") == "warn":
        score += 10

    detected = result.get("detected_type")
    if detected and detected != "unknown":
        score += 15

    count = max(0, int(result.get("site_count") or 0))
    if count >= 50:
        score += 25
    elif count >= 20:
        score += 20
    elif count >= 5:
        score += 15
    elif count > 0:
        score += 8
    elif result.get("searchable") is True:
        score += 10

    latency = result.get("response_ms")
    if isinstance(latency, (int, float)):
        if latency <= 800:
            score += 15
        elif latency <= 2000:
            score += 12
        elif latency <= 4000:
            score += 8
        elif latency <= 8000:
            score += 4

    if result.get("searchable") is True:
        score += 20
    elif result.get("searchable") is False:
        score += 0

    if score >= 80 and result.get("searchable") is True and (count >= 5 or count == 0):
        tier = "优选"
    elif score >= 60:
        tier = "观察"
    elif result.get("status") == "fail" and result.get("level") == "L1":
        # L1 is a lightweight reachability check; a transient outage is observed,
        # not permanently rejected. A later scheduled L1 can recover the source.
        tier = "观察"
    elif result.get("status") == "fail" or score < 35:
        tier = "淘汰"
    else:
        tier = "待复检"
    return min(score, 100), tier


def fingerprint_config_sites(sites: list[dict[str, Any]]) -> str | None:
    """Fingerprint provider identity while ignoring display names and order."""
    import hashlib
    import json
    from urllib.parse import urlsplit, urlunsplit

    identities = set()
    for site in sites:
        api = site.get("api")
        if not isinstance(api, str) or not api:
            continue
        api_kind = site.get("api_kind", "url")
        if api_kind == "url":
            parts = urlsplit(api)
            host = (parts.hostname or "").lower()
            if host.startswith("www."):
                host = host[4:]
            netloc = host
            if parts.port and not ((parts.scheme == "http" and parts.port == 80) or (parts.scheme == "https" and parts.port == 443)):
                netloc = host + ":" + str(parts.port)
            api = urlunsplit((parts.scheme.lower(), netloc, parts.path.rstrip("/"), parts.query, ""))
        ext = site.get("ext")
        identities.add(json.dumps([api_kind, api, site.get("type"), ext], sort_keys=True, ensure_ascii=False, separators=(",", ":")))
    if not identities:
        return None
    payload = "\n".join(sorted(identities)).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()
