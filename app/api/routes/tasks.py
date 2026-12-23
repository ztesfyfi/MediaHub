"""处理任务与近期日志查询接口，供管理页展示处理进度。"""
from fastapi import APIRouter, Depends, HTTPException, Query

from app.api.dependencies import require_admin
from app.services.tasks import process_logs, tasks

router = APIRouter(tags=["处理任务"], dependencies=[Depends(require_admin)])


@router.get("/tasks")
def list_tasks() -> list[dict]:
    return [task.to_dict() for task in tasks.list()]


@router.get("/tasks/{task_id}")
def get_task(task_id: str) -> dict:
    task = tasks.get(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    return task.to_dict()


@router.get("/logs")
def recent_logs(limit: int = Query(default=200, ge=1, le=500)) -> dict:
    items = process_logs.snapshot(limit)
    return {"count": len(items), "items": items}


@router.get("/scheduler")
def scheduler_status() -> dict:
    from app.core.config import settings

    return {
        "enabled": settings.auto_probe_enabled,
        "interval_hours": settings.auto_probe_interval_hours,
        "level": "L1",
        "limit": settings.auto_probe_limit,
        "next_run": "interval after service startup; scheduler waits one full interval",
    }
