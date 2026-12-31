import hashlib
import ipaddress
import secrets
import threading
import time
from datetime import datetime, timezone
from typing import Dict, Tuple

from fastapi import Header, HTTPException, Request, status
from sqlalchemy import select

from app.core.config import settings
from app import db as db_module
from app.models import AdminTokenState, AdminUser

_WINDOW_SECONDS = 15 * 60
_MAX_FAILURES = 5
_lock = threading.Lock()
_failures: Dict[str, Tuple[int, float]] = {}

ROLE_PERMISSIONS = {
    "admin": {"*"},
    "operator": {"read", "sources:write", "sites:write", "imports:write", "tasks:write", "shares:write"},
    "publisher": {"read", "publish:write"},
    "viewer": {"read"},
}


def _client_key(request: Request) -> str:
    peer = request.client.host if request.client else "unknown"
    if not settings.trusted_proxies or peer == "unknown":
        return peer
    try:
        peer_ip = ipaddress.ip_address(peer)
    except ValueError:
        return peer

    trusted_networks = []
    for value in settings.trusted_proxies.split(","):
        try:
            trusted_networks.append(ipaddress.ip_network(value.strip(), strict=False))
        except ValueError:
            continue
    if not any(peer_ip in network for network in trusted_networks):
        return peer

    forwarded = request.headers.get("x-forwarded-for", "")
    chain = [item.strip() for item in forwarded.split(",") if item.strip()]
    # Walk from the connected peer toward the original client. The first
    # address outside the configured proxy ranges is the client identity.
    for candidate in reversed(chain + [peer]):
        try:
            address = ipaddress.ip_address(candidate)
        except ValueError:
            return peer
        if not any(address in network for network in trusted_networks):
            return str(address)
    return str(peer_ip)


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
        if len(_failures) >= 10_000 and key not in _failures:
            expired = [
                client for client, (_, started) in _failures.items()
                if now - started > _WINDOW_SECONDS
            ]
            for client in expired:
                _failures.pop(client, None)
            if len(_failures) >= 10_000:
                oldest = min(_failures, key=lambda client: _failures[client][1])
                _failures.pop(oldest, None)
        _failures[key] = (count + 1, first)


def _clear_failures(key: str) -> None:
    with _lock:
        _failures.pop(key, None)


def _digest_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _authenticate(token: str) -> dict | None:
    """Resolve an individual user token first, then the legacy shared admin token."""
    digest = _digest_token(token)
    with db_module.SessionLocal() as db:
        user = db.scalar(select(AdminUser).where(AdminUser.token_hash == digest, AdminUser.is_active.is_(True)))
        if user is not None:
            return {"username": user.username, "role": user.role, "user_id": user.id, "legacy": False, "current": True}
        state = db.scalar(select(AdminTokenState).where(AdminTokenState.id == 1))
        if state is None:
            expected = settings.admin_token
            accepted = bool(expected) and secrets.compare_digest(token, expected)
            return {"username": "legacy-admin", "role": "admin", "user_id": None, "legacy": True, "current": accepted} if accepted else None
        current = secrets.compare_digest(digest, state.active_token_hash)
        if current:
            return {"username": "legacy-admin", "role": "admin", "user_id": None, "legacy": True, "current": True}
        previous_hash = state.previous_token_hash
        valid_until = state.previous_valid_until
        if previous_hash and valid_until:
            if valid_until.tzinfo is None:
                valid_until = valid_until.replace(tzinfo=timezone.utc)
            previous = datetime.now(timezone.utc) <= valid_until and secrets.compare_digest(digest, previous_hash)
            if previous:
                return {"username": "legacy-admin", "role": "admin", "user_id": None, "legacy": True, "current": False}
    return None


def _permission_for(request: Request) -> str:
    path, method = request.url.path, request.method.upper()
    if path == "/api/v1/admin" or path.startswith("/api/v1/admin/"):
        return "admin"

    def under(prefix: str) -> bool:
        return path == prefix or path.startswith(prefix + "/")

    if under("/api/v1/publish"):
        return "publish:write" if method not in {"GET", "HEAD", "OPTIONS"} else "read"
    if under("/api/v1/providers"):
        return "admin" if method not in {"GET", "HEAD", "OPTIONS"} else "read"
    if under("/api/v1/sources"):
        return "sources:write" if method not in {"GET", "HEAD", "OPTIONS"} else "read"
    if under("/api/v1/site-endpoints"):
        return "sites:write" if method not in {"GET", "HEAD", "OPTIONS"} else "read"
    if under("/api/v1/imports"):
        return "imports:write" if method not in {"GET", "HEAD", "OPTIONS"} else "read"
    if under("/api/v1/tasks") or path in {"/api/v1/logs", "/api/v1/scheduler"}:
        return "tasks:write" if method not in {"GET", "HEAD", "OPTIONS"} else "read"
    if under("/api/v1/uc/shares"):
        return "shares:write" if method not in {"GET", "HEAD", "OPTIONS"} else "read"

    # Fail closed for every unclassified protected API route, including reads.
    return "admin"


def require_admin(
    request: Request,
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
) -> None:
    """Backward-compatible dependency name; enforces the permission required by the route."""
    key = _client_key(request)
    request.state.admin_authenticated = False
    request.state.admin_token_current = False
    request.state.admin_user = None
    if _is_throttled(key):
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail="认证失败次数过多，请 15 分钟后再试")
    if not x_admin_token:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE if not settings.admin_token else status.HTTP_401_UNAUTHORIZED,
                            detail="请提供 X-Admin-Token")
    identity = _authenticate(x_admin_token)
    if identity is None:
        _record_failure(key)
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="令牌无效或用户已停用",
                            headers={"WWW-Authenticate": "Bearer"})
    _clear_failures(key)
    request.state.admin_authenticated = True
    request.state.admin_token_current = bool(identity["legacy"] and identity["current"])
    request.state.admin_user = identity
    required = _permission_for(request)
    permissions = ROLE_PERMISSIONS.get(identity["role"], set())
    if "*" not in permissions and required not in permissions:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=f"当前角色无权执行此操作，需要权限：{required}")
