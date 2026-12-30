import asyncio
import logging
import shutil
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from starlette.background import BackgroundTasks
from sqlalchemy import text

from app.api.dependencies import _client_key
from app.api.routes.admin_security import router as admin_security_router
from app.api.routes.admin_users import router as admin_users_router
from app.api.routes.catalog import router as catalog_router
from app.api.routes.detail import router as detail_router
from app.api.routes.imports import router as imports_router
from app.api.routes.publish import router as publish_router
from app.api.routes.providers import router as providers_router
from app.api.routes.search import router as search_router
from app.api.routes.site_endpoints import router as site_endpoints_router
from app.api.routes.sources import router as sources_router
from app.api.routes.tasks import router as tasks_router
from app.api.routes.uc_shares import router as uc_shares_router
from app.core.config import settings
from app import db as db_module
from app.db import init_db
from app.models import AdminAuditLog
from app.services.auto_probe import auto_probe_loop, site_endpoint_probe_loop
from app.services.tasks import process_logs, tasks

STATIC_DIR = Path(__file__).parent / "static"

_LOG_FORMAT = "%(asctime)s %(levelname)s [%(name)s] %(message)s"
logging.basicConfig(
    level=getattr(logging, settings.log_level.upper(), logging.INFO),
    format=_LOG_FORMAT,
)
process_logs.setFormatter(logging.Formatter(_LOG_FORMAT))
logging.getLogger().addHandler(process_logs)
logger = logging.getLogger("mediahub")


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    # Copy legacy Provider artifacts into the dedicated volume without deleting
    # the source copy; reject a symlinked legacy root and ignore nested symlinks.
    legacy_providers = Path("/data/providers")
    provider_root = Path(settings.providers_dir)
    migration_marker = provider_root / ".legacy-migration-complete"
    if legacy_providers.is_dir() and not migration_marker.exists():
        if legacy_providers.is_symlink():
            raise RuntimeError("旧 Provider 目录是符号链接，拒绝自动迁移；请先人工检查")
        provider_root.mkdir(parents=True, exist_ok=True)

        def ignore_legacy_symlinks(directory: str, names: list[str]) -> list[str]:
            return [name for name in names if (Path(directory) / name).is_symlink()]

        shutil.copytree(
            legacy_providers,
            provider_root,
            dirs_exist_ok=True,
            ignore=ignore_legacy_symlinks,
        )
        migration_marker.write_text("copied-from-/data/providers\\n", encoding="utf-8")
        logger.info("旧 Provider 文件已迁移到独立只读挂载卷")
    tasks.restore()
    scheduler = asyncio.create_task(auto_probe_loop())
    site_scheduler = asyncio.create_task(site_endpoint_probe_loop())
    logger.info("MediaHub %s 启动完成（环境=%s）", settings.version, settings.environment)
    try:
        yield
    finally:
        scheduler.cancel()
        site_scheduler.cancel()
        try:
            await scheduler
        except asyncio.CancelledError:
            pass
        try:
            await site_scheduler
        except asyncio.CancelledError:
            pass
        logger.info("MediaHub 已停止")


app = FastAPI(
    title=settings.app_name,
    description="个人影视资源采集、管理与发布中心",
    version=settings.version,
    lifespan=lifespan,
    docs_url="/docs" if settings.docs_enabled else None,
    redoc_url="/redoc" if settings.docs_enabled else None,
    openapi_url="/openapi.json" if settings.docs_enabled else None,
)

app.include_router(sources_router, prefix="/api/v1")

app.include_router(admin_security_router, prefix="/api/v1")
app.include_router(admin_users_router, prefix="/api/v1")
app.include_router(site_endpoints_router, prefix="/api/v1")
app.include_router(imports_router, prefix="/api/v1")
app.include_router(tasks_router, prefix="/api/v1")
app.include_router(uc_shares_router, prefix="/api/v1")
app.include_router(publish_router)
app.include_router(providers_router, prefix="/api/v1")
app.include_router(search_router, prefix="/api/v1")
app.include_router(detail_router, prefix="/api/v1")
app.include_router(catalog_router, prefix="/api/v1")
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")



_ADMIN_AUDIT_PREFIXES = (
    "/api/v1/providers",
    "/api/v1/sources",
    "/api/v1/site-endpoints",
    "/api/v1/imports",
    "/api/v1/tasks",
    "/api/v1/uc/shares",
    "/api/v1/publish",
    "/api/v1/admin/security",
    "/api/v1/admin/users",
)


def _persist_admin_audit(
    action: str,
    method: str,
    status_code: int,
    client_ip: str | None,
    user_agent: str | None,
    authenticated: bool,
) -> None:
    try:
        with db_module.SessionLocal() as db:
            db.add(AdminAuditLog(
                action=action[:240],
                method=method[:12],
                status_code=status_code,
                client_ip=client_ip[:64] if client_ip else None,
                user_agent=user_agent[:300] if user_agent else None,
                authenticated=authenticated,
            ))
            db.commit()
    except Exception:
        logger.exception("管理员审计日志写入失败")


@app.middleware("http")
async def admin_audit_middleware(request, call_next):
    """Persist admin write actions after the response, without query/body/credential data."""
    response = await call_next(request)
    path = request.url.path
    is_admin_route = any(path.startswith(prefix) for prefix in _ADMIN_AUDIT_PREFIXES)
    has_admin_header = bool(request.headers.get("x-admin-token"))
    authenticated = bool(getattr(request.state, "admin_authenticated", False))
    is_security_route = path.startswith("/api/v1/admin/security")
    is_write = request.method.upper() not in {"GET", "HEAD", "OPTIONS"}
    if is_admin_route and (is_write or is_security_route) and (
        has_admin_header or authenticated or is_security_route
    ):
        background = BackgroundTasks()
        if response.background is not None:
            background.add_task(response.background)
        background.add_task(
            _persist_admin_audit,
            path,
            request.method,
            response.status_code,
            _client_key(request),
            request.headers.get("user-agent", ""),
            authenticated,
        )
        response.background = background
    return response

@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    """The product homepage is the title-search experience."""
    return FileResponse(STATIC_DIR / "search.html")


@app.get("/api/v1/system", tags=["系统"])
def system_info() -> dict[str, str]:
    return {
        "name": settings.app_name,
        "version": settings.version,
        "status": settings.environment,
        "admin": "/admin",
        "search": "/",
        "providers": "/providers",
        "api_docs": "/docs" if settings.docs_enabled else "disabled",
        "health": "/health/ready",
    }


@app.get("/search", include_in_schema=False)
def search_page() -> FileResponse:
    return FileResponse(STATIC_DIR / "search.html")


@app.get("/providers", include_in_schema=False)
def providers_page() -> FileResponse:
    return FileResponse(STATIC_DIR / "providers.html")


@app.get("/admin", include_in_schema=False)
def admin_page() -> FileResponse:
    return FileResponse(STATIC_DIR / "admin.html")


@app.get("/health/live", tags=["健康检查"])
def liveness() -> dict[str, str]:
    return {"status": "alive"}


@app.get("/health/ready", tags=["健康检查"])
def readiness() -> dict[str, str]:
    with db_module.SessionLocal() as db:
        db.execute(text("SELECT 1"))
    return {"status": "ready", "database": "ok"}
