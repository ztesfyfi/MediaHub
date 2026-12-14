"""进程内后台任务注册表与处理日志缓冲。

MediaHub 面向单实例 NAS 部署，长耗时操作（如批量检测）用进程内任务跟踪即可，
不必引入外部队列。任务进度和日志同时写入日志系统，因此既能在管理页实时查看，
也能通过 `docker logs` 追踪处理过程。
"""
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
    """一次后台处理的进度快照。"""

    id: str
    kind: str
    total: int
    processed: int = 0
    success: int = 0
    failed: int = 0
    status: str = "pending"  # pending | running | done | failed
    message: str = ""
    created_at: float = field(default_factory=time.time)
    started_at: float | None = None
    finished_at: float | None = None
    logs: deque[str] = field(default_factory=lambda: deque(maxlen=MAX_TASK_LOGS))

    @property
    def progress(self) -> float:
        if not self.total:
            return 0.0
        return round(self.processed / self.total * 100, 1)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "status": self.status,
            "total": self.total,
            "processed": self.processed,
            "success": self.success,
            "failed": self.failed,
            "progress": self.progress,
            "message": self.message,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "logs": list(self.logs),
        }


class TaskManager:
    """线程安全的内存任务表，保留最近 MAX_TASKS 个任务。"""

    def __init__(self) -> None:
        self._tasks: dict[str, TaskRecord] = {}
        self._order: deque[str] = deque()
        self._lock = threading.Lock()
        self._running: set[asyncio.Task] = set()

    def create(self, kind: str, total: int = 0) -> TaskRecord:
        with self._lock:
            task = TaskRecord(id=uuid.uuid4().hex, kind=kind, total=total)
            self._tasks[task.id] = task
            self._order.append(task.id)
            while len(self._order) > MAX_TASKS:
                oldest = self._order.popleft()
                self._tasks.pop(oldest, None)
            return task

    def get(self, task_id: str) -> TaskRecord | None:
        with self._lock:
            return self._tasks.get(task_id)

    def list(self) -> list[TaskRecord]:
        with self._lock:
            return [self._tasks[i] for i in reversed(self._order) if i in self._tasks]

    def start(self, task: TaskRecord) -> None:
        task.status = "running"
        task.started_at = time.time()

    def log(self, task: TaskRecord, message: str) -> None:
        """记录一条处理日志：同时进入任务时间线与全局日志。"""
        line = f"{time.strftime('%H:%M:%S')} {message}"
        with self._lock:
            task.logs.append(line)
        logger.info("[%s %s] %s", task.kind, task.id[:8], message)

    def finish(self, task: TaskRecord, status: str = "done", message: str = "") -> None:
        task.status = status
        task.finished_at = time.time()
        if message:
            task.message = message
        logger.info("[%s %s] %s", task.kind, task.id[:8], message or status)

    def spawn(self, coro: Awaitable[None]) -> None:
        """在事件循环中启动后台协程，并持有强引用避免被回收。"""
        job = asyncio.create_task(coro)
        self._running.add(job)
        job.add_done_callback(self._running.discard)


class RingBufferHandler(logging.Handler):
    """把最近的处理日志保存在内存环形缓冲中，供管理页查询。"""

    def __init__(self, capacity: int = MAX_PROCESS_LOGS) -> None:
        super().__init__()
        self._buffer: deque[str] = deque(maxlen=capacity)
        self._lock = threading.Lock()

    def emit(self, record: logging.LogRecord) -> None:
        try:
            line = self.format(record)
        except Exception:  # noqa: BLE001 - 日志格式化失败不能影响主流程
            return
        with self._lock:
            self._buffer.append(line)

    def snapshot(self, limit: int) -> list[str]:
        with self._lock:
            items = list(self._buffer)
        return items[-limit:]


tasks = TaskManager()
process_logs = RingBufferHandler()
