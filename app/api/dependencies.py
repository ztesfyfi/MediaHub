import hashlib
import secrets
import threading
import time
from datetime import datetime, timezone
from typing import Dict, Tuple

from fastapi import Header, HTTPException, Request, status
from sqlalchemy import select

from app.core.config import settings
from app import db as db_module
from app.models import AdminTokenState

# Authentication failure throttling is process-local and intended for single-instance NAS use.
_WINDOW_SECONDS = 15 * 60
_MAX_FAILURES = 5
_lock = threading.Lock()
_failures: Dict[str, Tuple[int, float]] = {}


def _client_key(request: Request) -> str:
    # Only trust forwarded headers when the reverse proxy is configured as a trusted boundary.
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        return forwarded.split(",", 1)[0].strip()[:64]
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


def _digest_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _token_matches(token: str) -> tuple[bool, bool]:
    """Return (accepted, is_current); DB hashes take precedence after first rotation."""
    with db_module.SessionLocal() as db:
        state = db.scalar(select(AdminTokenState).where(AdminTokenState.id == 1))
        if state is None:
            expected = settings.admin_token
            accepted = bool(expected) and secrets.compare_digest(token, expected)
            return accepted, accepted
        digest = _digest_token(token)
        current = secrets.compare_digest(digest, state.active_token_hash)
        if current:
            return True, True
        previous_hash = state.previous_token_hash
        valid_until = state.previous_valid_until
        if not previous_hash or valid_until is None:
            return False, False
        if valid_until.tzinfo is None:
            valid_until = valid_until.replace(tzinfo=timezone.utc)
        previous_valid = datetime.now(timezone.utc) <= valid_until
        previous = previous_valid and secrets.compare_digest(digest, previous_hash)
        return previous, False


def require_admin(
    request: Request,
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
) -> None:
    key = _client_key(request)
    request.state.admin_authenticated = False
    request.state.admin_token_current = False
    if _is_throttled(key):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="认证失败次数过多，请 15 分钟后再试",
        )

    if not settings.admin_token and not x_admin_token:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="管理员令牌尚未配置，请设置 MEDIAHUB_ADMIN_TOKEN",
        )
    accepted = False
    is_current = False
    if x_admin_token:
        try:
            accepted, is_current = _token_matches(x_admin_token)
        except Exception:
            # Fail closed if token state cannot be read.
            accepted = False
    if not accepted:
        _record_failure(key)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="管理员令牌无效",
            headers={"WWW-Authenticate": "Bearer"},
        )
    _clear_failures(key)
    request.state.admin_authenticated = True
    request.state.admin_token_current = is_current
