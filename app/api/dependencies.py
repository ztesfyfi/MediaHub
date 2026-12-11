import secrets
import threading
import time
from typing import Dict, Tuple

from fastapi import Header, HTTPException, Request, status

from app.core.config import settings

# 认证失败限流：同一来源 15 分钟内连续失败 5 次，暂时拒绝认证请求。
# 使用进程内内存存储，适合单实例 NAS 部署；多实例场景应前置网关限流。
_WINDOW_SECONDS = 15 * 60
_MAX_FAILURES = 5
_lock = threading.Lock()
_failures: Dict[str, Tuple[int, float]] = {}


def _client_key(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        return forwarded.split(",", 1)[0].strip()
    return request.client.host if request.client else "unknown"


def _is_throttled(key: str) -> bool:
    with _lock:
        entry = _failures.get(key)
        if not entry:
            return False
        count, first = entry
        if time.monotonic() - first > _WINDOW_SECONDS:
            _failures.pop(key, None)
            return False
        return count >= _MAX_FAILURES


def _record_failure(key: str) -> None:
    with _lock:
        now = time.monotonic()
        count, first = _failures.get(key, (0, now))
        if now - first > _WINDOW_SECONDS:
            count, first = 0, now
        _failures[key] = (count + 1, first)


def _clear_failures(key: str) -> None:
    with _lock:
        _failures.pop(key, None)


def require_admin(
    request: Request,
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
) -> None:
    key = _client_key(request)
    if _is_throttled(key):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="认证失败次数过多，请 15 分钟后再试",
        )

    expected = settings.admin_token
    if not expected:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="管理员令牌尚未配置，请设置 MEDIAHUB_ADMIN_TOKEN",
        )
    if not x_admin_token or not secrets.compare_digest(x_admin_token, expected):
        _record_failure(key)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="管理员令牌无效",
            headers={"WWW-Authenticate": "Bearer"},
        )
    _clear_failures(key)
