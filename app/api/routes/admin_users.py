"""Admin-only management of individual API identities and roles."""
from __future__ import annotations
import hashlib
import secrets
import threading
from functools import wraps
from datetime import datetime, timezone
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session
from app.api.dependencies import require_admin
from app.db import get_db
from app.models import AdminUser

router = APIRouter(prefix="/admin/users", tags=["管理员用户"], dependencies=[Depends(require_admin)])
ROLES = {"admin", "operator", "publisher", "viewer"}
_ADMIN_USER_MUTATION_LOCK = threading.RLock()


def _serialize_admin_user_mutation(function):
    """Serialize last-admin checks under the documented single-worker deployment."""
    @wraps(function)
    def wrapped(*args, **kwargs):
        with _ADMIN_USER_MUTATION_LOCK:
            return function(*args, **kwargs)
    return wrapped


class UserCreate(BaseModel):
    username: str = Field(min_length=3, max_length=80, pattern=r"^[A-Za-z0-9_.-]+$")
    role: str = Field(default="viewer", pattern="^(admin|operator|publisher|viewer)$")


class UserRoleUpdate(BaseModel):
    role: str = Field(pattern="^(admin|operator|publisher|viewer)$")


def _read(user: AdminUser) -> dict:
    return {"id": user.id, "username": user.username, "role": user.role,
            "is_active": user.is_active, "created_at": user.created_at, "updated_at": user.updated_at}


@router.get("")
def list_users(db: Session = Depends(get_db)) -> list[dict]:
    return [_read(user) for user in db.scalars(select(AdminUser).order_by(AdminUser.id)).all()]


@router.post("", status_code=201)
@_serialize_admin_user_mutation
def create_user(payload: UserCreate, db: Session = Depends(get_db)) -> dict:
    if db.scalar(select(AdminUser.id).where(AdminUser.username == payload.username)):
        raise HTTPException(status_code=409, detail="用户名已存在")
    token = secrets.token_urlsafe(36)
    user = AdminUser(username=payload.username, token_hash=hashlib.sha256(token.encode()).hexdigest(),
                     role=payload.role, is_active=True)
    db.add(user)
    db.commit()
    db.refresh(user)
    return {**_read(user), "api_token": token,
            "warning": "令牌仅显示一次，请立即安全保存；数据库只保存令牌哈希。"}


@router.patch("/{user_id}/role")
@_serialize_admin_user_mutation
def update_role(user_id: int, payload: UserRoleUpdate, db: Session = Depends(get_db)) -> dict:
    user = db.get(AdminUser, user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="用户不存在")
    if user.is_active and user.role == "admin" and payload.role != "admin":
        other_admin = db.scalar(select(AdminUser.id).where(
            AdminUser.role == "admin", AdminUser.is_active.is_(True), AdminUser.id != user_id
        ))
        if other_admin is None:
            raise HTTPException(status_code=409, detail="至少保留一个启用的管理员账号")
    user.role = payload.role
    user.updated_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(user)
    return _read(user)


@router.post("/{user_id}/revoke")
@_serialize_admin_user_mutation
def revoke_user(user_id: int, db: Session = Depends(get_db)) -> dict:
    user = db.get(AdminUser, user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="用户不存在")
    if user.is_active and user.role == "admin":
        other_admin = db.scalar(select(AdminUser.id).where(
            AdminUser.role == "admin", AdminUser.is_active.is_(True), AdminUser.id != user_id
        ))
        if other_admin is None:
            raise HTTPException(status_code=409, detail="不能停用最后一个启用的管理员账号")
    user.is_active = False
    user.updated_at = datetime.now(timezone.utc)
    db.commit()
    return {"revoked": True, "user": _read(user)}


@router.post("/{user_id}/token/rotate")
@_serialize_admin_user_mutation
def rotate_user_token(user_id: int, db: Session = Depends(get_db)) -> dict:
    user = db.get(AdminUser, user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="用户不存在")
    if not user.is_active:
        raise HTTPException(status_code=409, detail="用户已停用，请先恢复账号")
    token = secrets.token_urlsafe(36)
    user.token_hash = hashlib.sha256(token.encode()).hexdigest()
    user.updated_at = datetime.now(timezone.utc)
    db.commit()
    return {"rotated": True, "api_token": token,
            "warning": "旧令牌已立即失效；新令牌仅显示一次，请立即安全保存。"}


@router.post("/{user_id}/activate")
@_serialize_admin_user_mutation
def activate_user(user_id: int, db: Session = Depends(get_db)) -> dict:
    user = db.get(AdminUser, user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="用户不存在")
    user.is_active = True
    user.updated_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(user)
    return {"activated": True, "user": _read(user)}
