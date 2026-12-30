from collections.abc import Generator
from pathlib import Path
import logging
import threading
import time

from sqlalchemy import create_engine, event
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.core.config import settings


class Base(DeclarativeBase):
    pass


sqlite_options = (
    {"check_same_thread": False, "timeout": 5}
    if settings.database_url.startswith("sqlite")
    else {}
)

engine = create_engine(
    settings.database_url,
    connect_args=sqlite_options,
    pool_pre_ping=True,
)

# SQLite permits only one writer. Serialize ORM commits inside this process so
# background probes, admin bulk actions, task persistence and publish snapshots
# do not contend unpredictably for the same write lock.
_SQLITE_COMMIT_LOCK = threading.RLock()
_sqlite_logger = logging.getLogger("mediahub.sqlite")


def _acquire_sqlite_commit_lock(session: Session) -> None:
    if not settings.database_url.startswith("sqlite"):
        return
    if session.info.get("_sqlite_commit_lock_held"):
        return
    started = time.monotonic()
    _SQLITE_COMMIT_LOCK.acquire()
    session.info["_sqlite_commit_lock_held"] = True
    waited_ms = (time.monotonic() - started) * 1000
    if waited_ms >= 250:
        _sqlite_logger.warning("SQLite 写入锁等待 %.0fms", waited_ms)


def _release_sqlite_commit_lock(session: Session) -> None:
    if session.info.pop("_sqlite_commit_lock_held", False):
        _SQLITE_COMMIT_LOCK.release()


@event.listens_for(Session, "before_flush")
def _serialize_sqlite_flush(session: Session, _flush_context, _instances) -> None:
    if session.new or session.dirty or session.deleted:
        _acquire_sqlite_commit_lock(session)


@event.listens_for(Session, "do_orm_execute")
def _serialize_sqlite_dml(execute_state) -> None:
    if execute_state.is_insert or execute_state.is_update or execute_state.is_delete:
        _acquire_sqlite_commit_lock(execute_state.session)


@event.listens_for(Session, "before_commit")
def _serialize_sqlite_commit(session: Session) -> None:
    _acquire_sqlite_commit_lock(session)


@event.listens_for(Session, "after_commit")
def _release_sqlite_commit(session: Session) -> None:
    _release_sqlite_commit_lock(session)


@event.listens_for(Session, "after_rollback")
def _release_sqlite_rollback(session: Session) -> None:
    _release_sqlite_commit_lock(session)


if settings.database_url.startswith("sqlite"):

    @event.listens_for(engine, "connect")
    def _configure_sqlite_connection(dbapi_connection, _connection_record) -> None:
        """Apply connection-scoped SQLite settings to every pooled connection."""
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA busy_timeout=5000")
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()


def checkpoint_sqlite(mode: str = "TRUNCATE") -> tuple[int, int, int] | None:
    """Checkpoint the WAL after write-heavy background work; safe for non-SQLite DBs."""
    if not settings.database_url.startswith("sqlite"):
        return None
    normalized = mode.upper()
    if normalized not in {"PASSIVE", "FULL", "RESTART", "TRUNCATE"}:
        raise ValueError("Unsupported SQLite checkpoint mode")
    with engine.connect() as connection:
        row = connection.exec_driver_sql(f"PRAGMA wal_checkpoint({normalized})").one()
        return int(row[0]), int(row[1]), int(row[2])

SessionLocal = sessionmaker(
    bind=engine,
    class_=Session,
    autoflush=False,
    autocommit=False,
    expire_on_commit=False,
)


def init_db() -> None:
    from app import models  # noqa: F401

    if settings.database_url.startswith("sqlite:///"):
        database_path = settings.database_url.removeprefix("sqlite:///")
        if database_path != ":memory:":
            Path(database_path).parent.mkdir(parents=True, exist_ok=True)

    if settings.database_url.startswith("sqlite"):
        with engine.begin() as connection:
            connection.exec_driver_sql("PRAGMA journal_mode=WAL")

    Base.metadata.create_all(bind=engine)

    # Additive SQLite upgrade for existing NAS volumes.
    if settings.database_url.startswith("sqlite"):
        additions = {
            "sources": {
                "quality_score": "INTEGER",
                "quality_tier": "VARCHAR(20) NOT NULL DEFAULT 'unrated'",
                "duplicate_of": "INTEGER",
                "content_fingerprint": "VARCHAR(64)",
            },
            "source_checks": {
                "site_count": "INTEGER NOT NULL DEFAULT 0",
                "searchable": "BOOLEAN",
                "detected_type": "VARCHAR(32)",
            },
        }
        with engine.begin() as connection:
            for table, columns in additions.items():
                present = {row[1] for row in connection.exec_driver_sql(f"PRAGMA table_info({table})").fetchall()}
                for column, ddl in columns.items():
                    if column not in present:
                        connection.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")
            connection.exec_driver_sql("CREATE INDEX IF NOT EXISTS ix_sources_quality_score ON sources (quality_score)")
            connection.exec_driver_sql("CREATE INDEX IF NOT EXISTS ix_sources_quality_tier ON sources (quality_tier)")
            connection.exec_driver_sql("CREATE INDEX IF NOT EXISTS ix_sources_content_fingerprint ON sources (content_fingerprint)")


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
