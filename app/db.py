from collections.abc import Generator
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import UniqueConstraint, create_engine, event, inspect
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker
from sqlalchemy.sql.sqltypes import DateTime, Float, Integer, Numeric, String, Text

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


def _alembic_config() -> Config:
    project_root = Path(__file__).resolve().parent.parent
    config = Config(str(project_root / "alembic.ini"))
    config.set_main_option("script_location", str(project_root / "migrations"))
    database_url = engine.url.render_as_string(hide_password=False)
    config.set_main_option("sqlalchemy.url", database_url.replace("%", "%%"))
    return config


def _column_types_match(expected, actual, dialect=None) -> bool:
    """Compare SQLAlchemy type semantics while accounting for dialect limitations."""
    dialect = dialect or engine.dialect
    expected_class = type(expected)
    actual_class = type(actual)
    if not (isinstance(expected, actual_class) or isinstance(actual, expected_class)):
        return False

    if isinstance(expected, String):
        if isinstance(expected, Text) != isinstance(actual, Text):
            return False
        if expected.length != actual.length:
            return False

    if isinstance(expected, Numeric):
        if expected.precision != actual.precision or expected.scale != actual.scale:
            return False

    # SQLite stores datetimes without timezone metadata, so reflection cannot
    # preserve DateTime(timezone=True); comparing that flag would reject valid
    # SQLite schemas after every Alembic upgrade.
    if (
        isinstance(expected, DateTime)
        and dialect.name != "sqlite"
        and expected.timezone != actual.timezone
    ):
        return False

    # Integer/float widths and other concrete SQL types can carry meaningful
    # semantics even when they share a Python type affinity.
    if isinstance(expected, (Integer, Float)):
        return (
            expected.compile(dialect=dialect).upper()
            == actual.compile(dialect=dialect).upper()
        )

    return True


def _schema_gaps(
    allowed_missing_tables: set[str] | None = None,
    *,
    skip_latest_indexes: bool = False,
) -> list[str]:
    """Validate legacy create_all databases before adopting them into Alembic."""
    allowed_missing_tables = allowed_missing_tables or set()
    inspector = inspect(engine)
    actual_tables = set(inspector.get_table_names())
    gaps: list[str] = []
    latest_tables = {
        "admin_users",
        "site_endpoints",
        "source_site_links",
        "site_endpoint_checks",
    }

    for table_name, table in Base.metadata.tables.items():
        if table_name not in actual_tables:
            if table_name not in allowed_missing_tables:
                gaps.append(f"缺少数据表 {table_name}")
            continue

        inspected_columns = {
            column["name"]: column for column in inspector.get_columns(table_name)
        }
        missing_columns = sorted(
            column.name for column in table.columns
            if column.name not in inspected_columns
        )
        if missing_columns:
            gaps.append(f"{table_name} 缺少字段：{', '.join(missing_columns)}")

        # Compare reflected SQLAlchemy types semantically; dialects may spell
        # equivalent types differently (for example, VARCHAR vs NVARCHAR).
        for expected_column in table.columns:
            actual_column = inspected_columns.get(expected_column.name)
            if actual_column is None:
                continue
            actual_type = actual_column["type"]
            if not _column_types_match(expected_column.type, actual_type, engine.dialect):
                expected_type = expected_column.type.compile(dialect=engine.dialect).upper()
                reflected_type = actual_type.compile(dialect=engine.dialect).upper()
                gaps.append(
                    f"{table_name}.{expected_column.name} 类型不匹配："
                    f"期望 {expected_type}，实际 {reflected_type}"
                )
            if bool(expected_column.nullable) != bool(actual_column.get("nullable", True)):
                gaps.append(
                    f"{table_name}.{expected_column.name} NULL 约束不匹配："
                    f"期望 nullable={expected_column.nullable}，"
                    f"实际 nullable={actual_column.get('nullable')}"
                )

        expected_pk = tuple(column.name for column in table.primary_key.columns)
        actual_pk = tuple(inspector.get_pk_constraint(table_name).get("constrained_columns") or ())
        if expected_pk != actual_pk:
            gaps.append(f"{table_name} 主键不匹配：期望 {expected_pk}，实际 {actual_pk}")

        expected_unique = {
            tuple(column.name for column in constraint.columns)
            for constraint in table.constraints
            if isinstance(constraint, UniqueConstraint)
        }
        actual_unique = {
            tuple(item.get("column_names") or ())
            for item in inspector.get_unique_constraints(table_name)
        }
        missing_unique = expected_unique - actual_unique
        if missing_unique:
            gaps.append(f"{table_name} 缺少唯一约束：{sorted(missing_unique)}")

        expected_fks = {
            (
                tuple(element.parent.name for element in constraint.elements),
                constraint.referred_table.name,
                tuple(element.column.name for element in constraint.elements),
                (constraint.ondelete or "").upper(),
            )
            for constraint in table.foreign_key_constraints
        }
        actual_fks = {
            (
                tuple(item.get("constrained_columns") or ()),
                item.get("referred_table"),
                tuple(item.get("referred_columns") or ()),
                (item.get("options") or {}).get("ondelete", "").upper(),
            )
            for item in inspector.get_foreign_keys(table_name)
        }
        missing_fks = expected_fks - actual_fks
        if missing_fks:
            gaps.append(f"{table_name} 缺少外键或级联规则：{sorted(missing_fks)}")

        if not skip_latest_indexes or table_name not in latest_tables:
            actual_indexes = {item["name"] for item in inspector.get_indexes(table_name)}
            missing_indexes = sorted(
                index.name for index in table.indexes
                if index.name and index.name not in actual_indexes
            )
            if missing_indexes:
                gaps.append(f"{table_name} 缺少索引：{', '.join(missing_indexes)}")

    return gaps


def init_db() -> None:
    """Upgrade the database exclusively through Alembic.

    Databases created by older MediaHub builds used create_all at startup. They
    are adopted once only after their pre-Alembic schema is checked; missing
    tables introduced by the latest migrations are then created by Alembic.
    """
    from app import models  # noqa: F401 - register all ORM tables

    if engine.url.database and engine.dialect.name == "sqlite" and engine.url.database != ":memory:":
        Path(engine.url.database).expanduser().resolve().parent.mkdir(parents=True, exist_ok=True)

    if engine.dialect.name == "sqlite":
        with engine.begin() as connection:
            connection.exec_driver_sql("PRAGMA journal_mode=WAL")

    config = _alembic_config()
    table_names = set(inspect(engine).get_table_names())
    app_tables = table_names - {"alembic_version"} - {
        name for name in table_names if name.startswith("sqlite_")
    }

    if "alembic_version" in table_names:
        command.upgrade(config, "head")
    elif not app_tables:
        command.upgrade(config, "head")
    else:
        latest_tables = {
            "admin_users",
            "site_endpoints",
            "source_site_links",
            "site_endpoint_checks",
        }
        gaps = _schema_gaps(
            allowed_missing_tables=latest_tables,
            skip_latest_indexes=True,
        )
        if gaps:
            raise RuntimeError(
                "检测到无法安全自动接管的旧数据库结构；已停止启动且未修改数据。"
                "请先备份数据库，再按迁移说明修复结构："
                + "；".join(gaps[:20])
            )

        latest_missing = latest_tables - table_names
        inspector = inspect(engine)
        latest_index_missing = False
        for table_name in latest_tables & table_names:
            expected_indexes = {
                index.name for index in Base.metadata.tables[table_name].indexes
                if index.name
            }
            actual_indexes = {
                item["name"] for item in inspector.get_indexes(table_name)
            }
            if expected_indexes - actual_indexes:
                latest_index_missing = True
                break

        if latest_missing or latest_index_missing:
            command.stamp(config, "c9d4e7a1b203")
            command.upgrade(config, "head")
        else:
            command.stamp(config, "head")

    final_gaps = _schema_gaps()
    if final_gaps:
        raise RuntimeError(
            "Alembic upgrade 后数据库结构仍不完整：" + "；".join(final_gaps[:20])
        )


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
