from collections.abc import Generator
from pathlib import Path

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
