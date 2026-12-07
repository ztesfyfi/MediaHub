from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from sqlalchemy import text

from app.api.routes.imports import router as imports_router
from app.api.routes.packages import admin_router as packages_admin_router, public_router as packages_public_router
from app.api.routes.sources import router as sources_router
from app.core.config import settings
from app.db import SessionLocal, init_db

STATIC_DIR = Path(__file__).parent / "static"


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    yield


app = FastAPI(
    title=settings.app_name,
    description="个人影视资源采集、管理与发布中心（开发中）",
    version="0.3.0",
    lifespan=lifespan,
)

app.include_router(sources_router, prefix="/api/v1")
app.include_router(imports_router, prefix="/api/v1")
app.include_router(packages_admin_router, prefix="/api/v1")
app.include_router(packages_public_router)


@app.get("/", tags=["系统"])
def index() -> dict[str, str]:
    return {
        "name": settings.app_name,
        "version": "0.3.0",
        "status": "development",
        "admin": "/admin",
        "api_docs": "/docs",
        "health": "/health/ready",
    }


@app.get("/admin", include_in_schema=False)
def admin_page() -> FileResponse:
    return FileResponse(STATIC_DIR / "admin.html")


@app.get("/health/live", tags=["健康检查"])
def liveness() -> dict[str, str]:
    return {"status": "alive"}


@app.get("/health/ready", tags=["健康检查"])
def readiness() -> dict[str, str]:
    with SessionLocal() as db:
        db.execute(text("SELECT 1"))
    return {"status": "ready", "database": "ok"}
