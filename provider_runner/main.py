"""Private execution API for untrusted provider artifacts.

This service runs separately from MediaHub, with a read-only provider volume,
no database mount, reduced Linux capabilities and container resource limits.
"""
from __future__ import annotations

import asyncio
import ctypes
import hashlib
import json
import os
import re
import resource
import signal
import sys
import uuid
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

PROTOCOL = "mediahub-provider-v1"
ROOT = Path(os.environ.get("PROVIDER_RUNNER_ROOT", "/providers")).resolve()
TOKEN = os.environ.get("PROVIDER_RUNNER_TOKEN", "")
MAX_REQUEST_BYTES = 256 * 1024
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,39}$")
ACTIONS = {"search", "detail", "resolve"}

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
_execution_slots = asyncio.Semaphore(2)


class ExecuteRequest(BaseModel):
    source_id: int = Field(ge=1)
    runtime: Literal["jar", "python"]
    version: str = Field(min_length=1, max_length=40)
    entry: Literal["provider.jar", "provider.py"]
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    action: str
    params: dict[str, Any]
    timeout_seconds: float = Field(ge=1, le=60)


def _authenticate(value: str | None) -> None:
    import hmac

    if not TOKEN or not value or not hmac.compare_digest(value, TOKEN):
        raise HTTPException(status_code=401, detail="unauthorized")


def _limits() -> None:
    # Applied in the child immediately before exec; Docker adds the outer cgroup limits.
    resource.setrlimit(resource.RLIMIT_CPU, (60, 60))
    resource.setrlimit(resource.RLIMIT_FSIZE, (4 * 1024 * 1024, 4 * 1024 * 1024))
    resource.setrlimit(resource.RLIMIT_NOFILE, (32, 32))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    if hasattr(resource, "RLIMIT_NPROC"):
        resource.setrlimit(resource.RLIMIT_NPROC, (16, 16))


def _provider_path(request: ExecuteRequest) -> tuple[Path, Path]:
    if not VERSION_RE.fullmatch(request.version):
        raise HTTPException(status_code=422, detail="invalid version")
    if request.action not in ACTIONS:
        raise HTTPException(status_code=422, detail="unsupported action")
    expected_entry = "provider.jar" if request.runtime == "jar" else "provider.py"
    if request.entry != expected_entry:
        raise HTTPException(status_code=422, detail="invalid entry for runtime")
    directory = ROOT / str(request.source_id) / request.runtime / request.version
    entry = directory / expected_entry
    resolved_dir = directory.resolve()
    resolved_entry = entry.resolve()
    if ROOT not in resolved_dir.parents or resolved_dir not in resolved_entry.parents:
        raise HTTPException(status_code=422, detail="provider path escapes artifact root")
    path_components = (
        ROOT / str(request.source_id),
        ROOT / str(request.source_id) / request.runtime,
        directory,
        entry,
    )
    if any(component.is_symlink() for component in path_components):
        raise HTTPException(status_code=404, detail="provider artifact path contains a symlink")
    if not resolved_entry.is_file():
        raise HTTPException(status_code=404, detail="provider artifact not found")
    digest = hashlib.sha256()
    with resolved_entry.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    if digest.hexdigest() != request.sha256:
        raise HTTPException(status_code=409, detail="provider artifact digest mismatch")
    return resolved_dir, resolved_entry


async def _execute(request: ExecuteRequest, directory: Path, entry: Path) -> dict:
    request_id = str(uuid.uuid4())
    payload = (
        json.dumps({
            "protocol": PROTOCOL,
            "request_id": request_id,
            "action": request.action,
            "params": request.params,
        }, ensure_ascii=False, separators=(",", ":")) + "\n"
    ).encode("utf-8")
    if len(payload) > MAX_REQUEST_BYTES:
        raise HTTPException(status_code=413, detail="provider request too large")

    if request.runtime == "jar":
        command = [
            "java", "-Xms16m", "-Xmx128m", "-XX:+UseSerialGC",
            "-Djava.io.tmpdir=/tmp", "-jar", str(entry),
        ]
    else:
        command = [sys.executable, "-I", "-B", str(entry)]
    proxy_url = "http://provider-egress-gateway:3128"
    env = {
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "LANG": "C.UTF-8",
        "HOME": "/tmp",
        "TMPDIR": "/tmp",
        "HTTP_PROXY": proxy_url,
        "HTTPS_PROXY": proxy_url,
        "http_proxy": proxy_url,
        "https_proxy": proxy_url,
        "NO_PROXY": "localhost,127.0.0.1",
        "no_proxy": "localhost,127.0.0.1",
        "JAVA_TOOL_OPTIONS": (
            "-Djava.io.tmpdir=/tmp "
            "-Dhttp.proxyHost=provider-egress-gateway -Dhttp.proxyPort=3128 "
            "-Dhttps.proxyHost=provider-egress-gateway -Dhttps.proxyPort=3128"
        ),
    }
    async def read_limited(stream: asyncio.StreamReader, limit: int) -> bytes:
        chunks: list[bytes] = []
        total = 0
        while chunk := await stream.read(65536):
            total += len(chunk)
            if total > limit:
                raise ValueError("provider output limit exceeded")
            chunks.append(chunk)
        return b"".join(chunks)

    process = None
    try:
        process = await asyncio.create_subprocess_exec(
            *command,
            cwd=str(directory),
            env=env,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            limit=MAX_RESPONSE_BYTES + 1,
            start_new_session=True,
            preexec_fn=_limits,
        )
        process.stdin.write(payload)
        await process.stdin.drain()
        process.stdin.close()
        stdout_task = asyncio.create_task(read_limited(process.stdout, MAX_RESPONSE_BYTES))
        stderr_task = asyncio.create_task(read_limited(process.stderr, 64 * 1024))
        wait_task = asyncio.create_task(process.wait())
        stdout, stderr, _ = await asyncio.wait_for(
            asyncio.gather(stdout_task, stderr_task, wait_task),
            timeout=request.timeout_seconds,
        )
        # Reap detached descendants left in this execution's process group.
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    except asyncio.CancelledError:
        if process is not None:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            await process.wait()
        raise
    except asyncio.TimeoutError as exc:
        if process is not None:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            await process.wait()
        raise HTTPException(status_code=504, detail="provider execution timed out") from exc
    except ValueError as exc:
        if process is not None:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            await process.wait()
        raise HTTPException(status_code=413, detail=str(exc)) from exc
    except OSError as exc:
        if process is not None and process.returncode is None:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            await process.wait()
        raise HTTPException(status_code=503, detail=f"provider runtime unavailable: {exc}") from exc

    if len(stdout) > MAX_RESPONSE_BYTES:
        raise HTTPException(status_code=413, detail="provider response too large")
    if process.returncode != 0:
        detail = stderr.decode("utf-8", errors="replace")[-1000:]
        raise HTTPException(status_code=422, detail=f"provider exited {process.returncode}: {detail}")
    try:
        lines = [line for line in stdout.splitlines() if line.strip()]
        if len(lines) != 1:
            raise ValueError("stdout must contain exactly one JSON line")
        response = json.loads(lines[0])
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=f"invalid provider response: {exc}") from exc
    if not isinstance(response, dict) or response.get("protocol") != PROTOCOL:
        raise HTTPException(status_code=422, detail="provider protocol mismatch")
    if response.get("request_id") != request_id:
        raise HTTPException(status_code=422, detail="provider request id mismatch")
    if response.get("ok") is not True or "data" not in response:
        error = response.get("error") or {}
        raise HTTPException(status_code=422, detail=str(error.get("message") or "provider failed"))
    return response["data"]


@app.on_event("startup")
async def harden_process() -> None:
    # Prevent same-UID child processes from reading the runner's environment/memory via /proc.
    try:
        ctypes.CDLL(None).prctl(4, 0, 0, 0, 0)  # PR_SET_DUMPABLE = 0
    except Exception:
        pass


@app.middleware("http")
async def limit_internal_request_size(request: Request, call_next):
    if request.url.path == "/internal/execute":
        content_length = request.headers.get("content-length")
        if content_length:
            try:
                if int(content_length) > MAX_REQUEST_BYTES + 8192:
                    return JSONResponse(
                        status_code=413,
                        content={"detail": "provider request too large"},
                    )
            except ValueError:
                return JSONResponse(status_code=400, content={"detail": "invalid content length"})
    return await call_next(request)


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/internal/execute")
async def execute(
    request: ExecuteRequest,
    x_runner_token: str | None = Header(default=None, alias="X-Runner-Token"),
) -> dict:
    _authenticate(x_runner_token)
    directory, entry = _provider_path(request)
    async with _execution_slots:
        return {"data": await _execute(request, directory, entry)}
