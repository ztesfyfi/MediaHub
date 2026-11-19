import secrets

from fastapi import Header, HTTPException, status

from app.core.config import settings


def require_admin(x_admin_token: str | None = Header(default=None, alias="X-Admin-Token")) -> None:
    expected = settings.admin_token
    if not expected:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="管理员令牌尚未配置，请设置 MEDIAHUB_ADMIN_TOKEN",
        )
    if not x_admin_token or not secrets.compare_digest(x_admin_token, expected):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="管理员令牌无效",
            headers={"WWW-Authenticate": "Bearer"},
        )
