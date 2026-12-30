"""Administrator token rotation and append-only audit log endpoints."""
from __future__ import annotations

import hashlib
import secrets
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.dependencies import require_admin
from app.core.config import settings
from app.db import get_db
from app.models import AdminAuditLog, AdminTokenState

router = APIRouter(
    prefix="/admin/security",
    tags=["管理员安全"],
    dependencies=[Depends(require_admin)],
)


class TokenRotationRequest(BaseModel):
    grace_seconds: int = Field(default=60, ge=0, le=300)


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


@router.post("/token/rotate")
def rotate_admin_token(
    payload: TokenRotationRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> dict:
    """Rotate the administrator token; the newly generated secret is returned only once."""
    if not getattr(request.state, "admin_token_current", False):
        raise HTTPException(status_code=403, detail="必须使用当前有效令牌才能轮换")
    state = db.scalar(select(AdminTokenState).where(AdminTokenState.id == 1))
    if state is None:
        if not settings.admin_token:
            raise HTTPException(status_code=503, detail="缺少初始 MEDIAHUB_ADMIN_TOKEN")
        state = AdminTokenState(
            id=1,
            active_token_hash=_digest(settings.admin_token),
            previous_token_hash=None,
            previous_valid_until=None,
        )
        db.add(state)
        db.flush()

    new_token = secrets.token_urlsafe(32)
    old_hash = state.active_token_hash
    state.active_token_hash = _digest(new_token)
    state.previous_token_hash = old_hash if payload.grace_seconds else None
    state.previous_valid_until = (
        datetime.now(timezone.utc) + timedelta(seconds=payload.grace_seconds)
        if payload.grace_seconds else None
    )
    state.updated_at = datetime.now(timezone.utc)
    db.commit()
    return {
        "rotated": True,
        "admin_token": new_token,
        "previous_token_grace_seconds": payload.grace_seconds,
        "warning": "请立即安全保存新令牌；它只在本次响应中显示一次。",
    }


@router.get("/audit")
def list_admin_audit_logs(
    limit: int = 100,
    db: Session = Depends(get_db),
) -> list[dict]:
    if limit < 1 or limit > 500:
        raise HTTPException(status_code=422, detail="limit 必须在 1-500 之间")
    rows = db.scalars(
        select(AdminAuditLog).order_by(AdminAuditLog.id.desc()).limit(limit)
    ).all()
    return [{
        "id": row.id,
        "action": row.action,
        "method": row.method,
        "status_code": row.status_code,
        "client_ip": row.client_ip,
        "user_agent": row.user_agent,
        "authenticated": row.authenticated,
        "created_at": row.created_at,
    } for row in rows]
