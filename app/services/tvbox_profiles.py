"""Build isolated TVBox runtime profiles from one canonical source registry.

This module is a publishing step. It does not execute providers and it does not
fan out JAR/Python calls when a TVBox client searches.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any, Iterable, Literal

Runtime = Literal["jar", "python"]


def version_key(version: str) -> tuple:
    """Compare version strings numerically instead of lexicographically.

    ``1.10.0`` must sort after ``1.9.0``, which a plain string comparison
    would get wrong. Each numeric segment is compared as an integer.
    """
    parts = re.split(r"[._\-]+", version.strip())
    key: list[tuple[int, Any]] = []
    for part in parts:
        if part.isdigit():
            key.append((1, int(part)))
        elif part:
            key.append((0, part.lower()))
    return tuple(key)


@dataclass(frozen=True)
class RuntimeArtifact:
    runtime: Runtime
    entry: str
    version: str
    sha256: str
    verified: bool
    capabilities: tuple[str, ...]


@dataclass(frozen=True)
class LogicalSource:
    source_id: str
    name: str
    enabled: bool
    priority: int
    artifacts: tuple[RuntimeArtifact, ...]


class ProfileBuildError(ValueError):
    pass


def build_tvbox_profile(
    sources: Iterable[LogicalSource],
    runtime: Runtime,
    *,
    protocol_version: str = "mediahub-provider-v1",
) -> dict[str, Any]:
    """Create exactly one runtime-specific TVBox response snapshot."""
    if runtime not in ("jar", "python"):
        raise ProfileBuildError("runtime 只能是 jar 或 python")

    source_list = list(sources)
    entries: list[dict[str, Any]] = []
    priorities: dict[str, int] = {}
    seen_ids: set[str] = set()
    for source in source_list:
        if not source.enabled:
            continue
        if not source.source_id or source.source_id in seen_ids:
            raise ProfileBuildError("logical source ID 为空或重复")
        seen_ids.add(source.source_id)
        priorities[source.source_id] = source.priority

        compatible = [
            artifact for artifact in source.artifacts
            if artifact.runtime == runtime and artifact.verified
        ]
        if not compatible:
            continue
        artifact = max(compatible, key=lambda item: version_key(item.version))
        if not artifact.entry or not artifact.sha256:
            continue
        entries.append({
            "key": source.source_id,
            "name": source.name,
            "runtime": runtime,
            "entry": artifact.entry,
            "version": artifact.version,
            "sha256": artifact.sha256,
            "capabilities": sorted(set(artifact.capabilities)),
        })

    entries.sort(key=lambda item: (-priorities[item["key"]], item["key"]))
    payload = {
        "profile": "java" if runtime == "jar" else "python",
        "runtime": runtime,
        "protocol": protocol_version,
        "sources": entries,
    }
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    payload["snapshot_sha256"] = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return payload


def validate_profile_is_single_runtime(profile: dict[str, Any], expected: Runtime) -> None:
    if profile.get("runtime") != expected:
        raise ProfileBuildError("profile runtime 与请求类型不匹配")
    for source in profile.get("sources", []):
        if source.get("runtime") != expected:
            raise ProfileBuildError("profile 混入了其他运行时的接口")
