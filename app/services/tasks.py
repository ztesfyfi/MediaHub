"""SQLite-backed task registry and bounded process log."""
from __future__ import annotations

import asyncio
import logging
import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Awaitable

logger = logging.getLogger("mediahub.task")
MAX_TASKS = 50
MAX_TASK_LOGS = 300
MAX_PROCESS_LOGS = 300


@dataclass
class TaskRecord:
    id: str
    kind: str
    total: int
    processed: int = 0
    success: int = 0
    failed: int = 0
    status: str = "pending"
    message: str = ""
    created_at: float = field(default_factory=time.time)
    started_at: float | None = None
    finished_at: float | None = None
    logs: deque[str] = field(default_factory=lambda: deque(maxlen=MAX_TASK_LOGS))

    @property
    def progress(self) -> float:
        return round(self.processed / self.total * 100, 1) if self.total else 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id, "kind": self.kind, "status": self.status,
            "total": self.total, "processed": self.processed,
            "success": self.success, "failed": self.failed,
            "progress": self.progress, "message": self.message,
            "created_at": self.created_at, "started_at": self.started_at,
            "finished_at": self.finished_at, "logs": list(self.logs),
        }


class TaskManager:
    """Thread-safe in-memory cache backed by SQLite; no external queue."""

    def __init__(self) -> None:
        self._tasks: dict[str, TaskRecord] = {}
        self._order: deque[str] = deque()
        self._lock = threading.RLock()
        self._running: set[asyncio.Task] = set()
        self._pending_log_writes: dict[str, int] = {}
        self._log_flush_interval = 20

    def _persist(self, task: TaskRecord) -> None:
        # Snapshot mutable state under the lock; perform SQLite I/O afterwards.
        with self._lock:
            snapshot = {
                "id": task.id, "kind": task.kind, "status": task.status,
                "total": task.total, "processed": task.processed,
                "success": task.success, "failed": task.failed,
                "message": task.message, "created_at": task.created_at,
                "started_at": task.started_at, "finished_at": task.finished_at,
                "logs": list(task.logs),
            }
        # Import lazily to avoid a module cycle during SQLAlchemy model loading.
        try:
            from app.db import SessionLocal
            from app.models import TaskExecution

            with SessionLocal() as db:
                row = db.get(TaskExecution, snapshot["id"])
                if row is None:
                    row = TaskExecution(id=snapshot["id"], kind=snapshot["kind"],
                                        status=snapshot["status"],
                                        created_at=snapshot["created_at"])
                    db.add(row)
                row.kind = snapshot["kind"]
                row.status = snapshot["status"]
                row.total = snapshot["total"]
                row.processed = snapshot["processed"]
                row.success = snapshot["success"]
                row.failed = snapshot["failed"]
                row.message = snapshot["message"]
                row.started_at = snapshot["started_at"]
                row.finished_at = snapshot["finished_at"]
                row.logs = snapshot["logs"]
                db.commit()
        except Exception:  # noqa: BLE001 - task execution must continue if persistence is temporarily unavailable
            logger.exception("任务状态写入 SQLite 失败：%s", task.id)

    def restore(self) -> None:
        from sqlalchemy import select
        from app.db import SessionLocal
        from app.models import TaskExecution

        with SessionLocal() as db:
            rows = db.scalars(
                select(TaskExecution).order_by(TaskExecution.created_at.desc()).limit(MAX_TASKS)
            ).all()
            snapshots = [
                {
                    "id": row.id, "kind": row.kind, "total": row.total,
                    "processed": row.processed, "success": row.success, "failed": row.failed,
                    "status": row.status, "message": row.message, "created_at": row.created_at,
                    "started_at": row.started_at, "finished_at": row.finished_at,
                    "logs": list(row.logs or []),
                }
                for row in rows
            ]

        restored = []
        for data in reversed(snapshots):
            task = TaskRecord(
                id=data["id"], kind=data["kind"], total=data["total"],
                processed=data["processed"], success=data["success"], failed=data["failed"],
                status=data["status"], message=data["message"], created_at=data["created_at"],
                started_at=data["started_at"], finished_at=data["finished_at"],
                logs=deque(data["logs"], maxlen=MAX_TASK_LOGS),
            )
            if task.status in {"pending", "running"}:
                task.status = "failed"
                task.finished_at = time.time()
                task.message = "服务重启，任务未完成；可重新执行"
                task.logs.append(time.strftime("%H:%M:%S") + " 服务重启，任务中断")
                self._persist(task)
            restored.append(task)
        with self._lock:
            self._tasks = {task.id: task for task in restored}
            self._order = deque(task.id for task in restored)

    def _trim_persisted(self) -> None:
        from sqlalchemy import delete, select
        from app.db import SessionLocal
        from app.models import TaskExecution

        keep_ids = select(TaskExecution.id).order_by(TaskExecution.created_at.desc()).limit(MAX_TASKS)
        with SessionLocal() as db:
            db.execute(delete(TaskExecution).where(TaskExecution.id.not_in(keep_ids)))
            db.commit()

    def create(self, kind: str, total: int = 0) -> TaskRecord:
        with self._lock:
            task = TaskRecord(id=uuid.uuid4().hex, kind=kind, total=total)
            self._tasks[task.id] = task
            self._order.append(task.id)
            while len(self._order) > MAX_TASKS:
                oldest = self._order.popleft()
                self._tasks.pop(oldest, None)
                self._pending_log_writes.pop(oldest, None)
        self._persist(task)
        self._trim_persisted()
        return task

    def get(self, task_id: str) -> TaskRecord | None:
        with self._lock:
            return self._tasks.get(task_id)

    def list(self) -> list[TaskRecord]:
        with self._lock:
            return [self._tasks[i] for i in reversed(self._order) if i in self._tasks]

    def start(self, task: TaskRecord) -> None:
        with self._lock:
            task.status = "running"
            task.started_at = time.time()
        self._persist(task)

    def log(self, task: TaskRecord, message: str) -> None:
        line = f"{time.strftime('%H:%M:%S')} {message}"
        should_flush = False
        with self._lock:
            task.logs.append(line)
            # Persist the first progress line promptly, then batch subsequent
            # lines so a short task still survives an immediate process restart.
            if task.id not in self._pending_log_writes:
                self._pending_log_writes[task.id] = 0
                should_flush = True
            else:
                pending = self._pending_log_writes[task.id] + 1
                if pending >= self._log_flush_interval:
                    self._pending_log_writes[task.id] = 0
                    should_flush = True
                else:
                    self._pending_log_writes[task.id] = pending
        if should_flush:
            self._persist(task)
        logger.info("[%s %s] %s", task.kind, task.id[:8], message)

    def finish(self, task: TaskRecord, status: str = "done", message: str = "") -> None:
        with self._lock:
            task.status = status
            task.finished_at = time.time()
            if message:
                task.message = message
            self._pending_log_writes.pop(task.id, None)
        # Always flush the final state and any log lines since the last batch.
        self._persist(task)
        logger.info("[%s %s] %s", task.kind, task.id[:8], message or status)

    def spawn(self, coro: Awaitable[None]) -> None:
        job = asyncio.create_task(coro)
        self._running.add(job)
        job.add_done_callback(self._running.discard)


class RingBufferHandler(logging.Handler):
    def __init__(self, capacity: int = MAX_PROCESS_LOGS) -> None:
        super().__init__()
        self._buffer: deque[str] = deque(maxlen=capacity)
        self._lock = threading.Lock()

    def emit(self, record: logging.LogRecord) -> None:
        try:
            line = self.format(record)
        except Exception:  # noqa: BLE001
            return
        with self._lock:
            self._buffer.append(line)

    def snapshot(self, limit: int) -> list[str]:
        with self._lock:
            items = list(self._buffer)
        return items[-limit:]


tasks = TaskManager()
process_logs = RingBufferHandler()
