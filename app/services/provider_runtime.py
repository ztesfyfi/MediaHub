"""Isolated JSONL runtime bridge for trusted JAR and Python site providers."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

PROTOCOL = "mediahub-provider-v1"
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
ALLOWED_ACTIONS = {"search", "detail", "resolve"}


class ProviderRuntimeError(RuntimeError):
    """A provider could not be executed or returned an invalid response."""


@dataclass(frozen=True)
class ProviderManifest:
    plugin_id: str
    runtime: str
    entry: str
    capabilities: tuple[str, ...]
    timeout_seconds: float = 12.0


def load_manifest(path: Path) -> ProviderManifest:
    """Load and validate a local JSON manifest without executing plugin code."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ProviderRuntimeError(f"无法读取 Provider manifest: {exc}") from exc

    runtime = raw.get("runtime")
    if runtime not in {"jar", "python"}:
        raise ProviderRuntimeError("runtime 必须是 jar 或 python")
    entry = raw.get("entry")
    if not isinstance(entry, str) or not entry.strip():
        raise ProviderRuntimeError("manifest 缺少有效 entry")
    entry_path = Path(entry)
    if entry_path.is_absolute() or ".." in entry_path.parts:
        raise ProviderRuntimeError("entry 必须位于插件目录内")
    capabilities = raw.get("capabilities", [])
    if not isinstance(capabilities, list) or not all(
        item in ALLOWED_ACTIONS for item in capabilities
    ):
        raise ProviderRuntimeError("manifest capabilities 无效")
    timeout = raw.get("timeout_seconds", 12)
    if not isinstance(timeout, (int, float)) or not 1 <= timeout <= 60:
        raise ProviderRuntimeError("timeout_seconds 必须在 1 到 60 秒之间")
    plugin_id = raw.get("id")
    if not isinstance(plugin_id, str) or not plugin_id.strip():
        raise ProviderRuntimeError("manifest 缺少 id")
    return ProviderManifest(
        plugin_id=plugin_id,
        runtime=runtime,
        entry=entry,
        capabilities=tuple(capabilities),
        timeout_seconds=float(timeout),
    )


async def run_provider(
    manifest: ProviderManifest,
    plugin_dir: Path,
    action: str,
    params: dict[str, Any],
    *,
    java_bin: str = "java",
) -> dict[str, Any]:
    """Run one provider action using JSON Lines over stdin/stdout.

    Only trusted, administrator-installed plugins should be passed here.
    """
    if action not in ALLOWED_ACTIONS:
        raise ProviderRuntimeError(f"不支持的动作: {action}")
    if action not in manifest.capabilities:
        raise ProviderRuntimeError(f"Provider 未声明 {action} 能力")
    root = plugin_dir.resolve()
    entry = (root / manifest.entry).resolve()
    if root not in entry.parents or not entry.is_file():
        raise ProviderRuntimeError("Provider entry 不存在或越出插件目录")

    # Production never executes third-party code in the API container.
    from app.core.config import settings

    if settings.provider_runner_url:
        if not settings.provider_runner_token:
            raise ProviderRuntimeError("Provider Runner token 未配置，已拒绝执行")
        try:
            relative = root.relative_to(Path(settings.providers_dir).resolve())
            if len(relative.parts) != 3:
                raise ValueError("invalid provider directory layout")
            source_id, runtime, version = relative.parts
            if runtime != manifest.runtime or not source_id.isdigit():
                raise ValueError("provider directory metadata mismatch")
            import hashlib
            digest = hashlib.sha256(entry.read_bytes()).hexdigest()
            import aiohttp
            timeout = aiohttp.ClientTimeout(total=manifest.timeout_seconds + 8)
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.post(
                    settings.provider_runner_url.rstrip("/") + "/internal/execute",
                    headers={"X-Runner-Token": settings.provider_runner_token},
                    json={
                        "source_id": int(source_id),
                        "runtime": manifest.runtime,
                        "version": version,
                        "entry": manifest.entry,
                        "sha256": digest,
                        "action": action,
                        "params": params,
                        "timeout_seconds": manifest.timeout_seconds,
                    },
                ) as response:
                    body = await response.json(content_type=None)
                    if response.status >= 400:
                        detail = body.get("detail", "Provider Runner execution failed")
                        raise ProviderRuntimeError(str(detail)[:1000])
                    if not isinstance(body, dict) or "data" not in body:
                        raise ProviderRuntimeError("Provider Runner 返回格式无效")
                    return body["data"]
        except ProviderRuntimeError:
            raise
        except Exception as exc:
            raise ProviderRuntimeError(f"Provider Runner 不可用: {exc}") from exc
    if settings.is_production:
        raise ProviderRuntimeError("生产环境未配置隔离 Provider Runner，已拒绝本地执行")

    if manifest.runtime == "jar":
        command = [java_bin, "-jar", str(entry)]
    elif manifest.runtime == "python":
        command = [sys.executable, str(entry)]
    else:  # defensive: manifests should be validated before this point
        raise ProviderRuntimeError("未知 Provider runtime")

    request_id = str(uuid.uuid4())
    request = {
        "protocol": PROTOCOL,
        "request_id": request_id,
        "action": action,
        "params": params,
    }
    payload = (json.dumps(request, ensure_ascii=False, separators=(",", ":")) + "\n").encode()
    env = {
        "PATH": os.environ.get("PATH", ""),
        "LANG": "C.UTF-8",
        "MEDIAHUB_PROVIDER_PROTOCOL": PROTOCOL,
    }
    if manifest.runtime == "jar":
        # Keep short-lived Java spiders within a predictable NAS memory budget.
        env["JAVA_TOOL_OPTIONS"] = "-Xms16m -Xmx128m -XX:+UseSerialGC"
    try:
        process = await asyncio.create_subprocess_exec(
            *command,
            cwd=str(root),
            env=env,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            limit=MAX_RESPONSE_BYTES + 1,
        )
        stdout, stderr = await asyncio.wait_for(
            process.communicate(payload), timeout=manifest.timeout_seconds
        )
    except asyncio.TimeoutError as exc:
        if "process" in locals() and process.returncode is None:
            process.kill()
            await process.wait()
        raise ProviderRuntimeError("Provider 执行超时") from exc
    except OSError as exc:
        raise ProviderRuntimeError(f"无法启动 Provider: {exc}") from exc

    if len(stdout) > MAX_RESPONSE_BYTES:
        raise ProviderRuntimeError("Provider 响应超过 2 MiB 限制")
    if process.returncode != 0:
        detail = stderr.decode("utf-8", errors="replace")[-1000:]
        raise ProviderRuntimeError(f"Provider 退出码 {process.returncode}: {detail}")
    try:
        lines = [line for line in stdout.splitlines() if line.strip()]
        if len(lines) != 1:
            raise ValueError("stdout 必须且只能包含一行 JSON")
        response = json.loads(lines[0])
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise ProviderRuntimeError(f"Provider 响应格式无效: {exc}") from exc

    if not isinstance(response, dict) or response.get("protocol") != PROTOCOL:
        raise ProviderRuntimeError("Provider 协议版本不匹配")
    if response.get("request_id") != request_id:
        raise ProviderRuntimeError("Provider request_id 不匹配")
    if response.get("ok") is not True:
        error = response.get("error") or {}
        raise ProviderRuntimeError(str(error.get("message") or "Provider 返回失败"))
    if "data" not in response:
        raise ProviderRuntimeError("Provider 响应缺少 data")
    return response["data"]
