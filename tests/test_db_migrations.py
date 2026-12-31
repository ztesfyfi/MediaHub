from sqlalchemy import create_engine, inspect
from sqlalchemy.dialects.mssql import NVARCHAR
from sqlalchemy.dialects.postgresql import dialect as postgresql_dialect
from sqlalchemy.sql.sqltypes import DateTime, String, Text

from app import db as db_module
from app.db import Base


def _use_database(path, monkeypatch):
    engine = create_engine(
        f"sqlite:///{path}",
        connect_args={"check_same_thread": False, "timeout": 5},
    )
    monkeypatch.setattr(db_module, "engine", engine)
    return engine


def test_reflected_type_comparison_accepts_equivalent_dialect_types():
    assert db_module._column_types_match(String(80), NVARCHAR(80))
    assert db_module._column_types_match(Text(), Text())
    assert not db_module._column_types_match(String(80), String(64))
    assert not db_module._column_types_match(Text(), String())
    assert not db_module._column_types_match(
        DateTime(timezone=True), DateTime(timezone=False), postgresql_dialect()
    )


def test_sqlite_reflected_datetime_matches_model_datetime():
    engine = create_engine("sqlite://")
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "CREATE TABLE reflected_datetime (created_at DATETIME NOT NULL)"
        )
    reflected = inspect(engine).get_columns("reflected_datetime")[0]["type"]
    assert db_module._column_types_match(DateTime(timezone=True), reflected, engine.dialect)
    engine.dispose()


def test_empty_database_is_created_by_alembic_migrations(tmp_path, monkeypatch):
    engine = _use_database(tmp_path / "fresh.db", monkeypatch)
    db_module.init_db()
    inspector = inspect(engine)
    tables = set(inspector.get_table_names())
    assert "alembic_version" in tables
    assert {
        "sources", "site_endpoints", "source_site_links",
        "site_endpoint_checks", "admin_users", "provider_artifacts",
    }.issubset(tables)
    with engine.connect() as connection:
        version = connection.exec_driver_sql("SELECT version_num FROM alembic_version").scalar_one()
    assert version == "e2f6a8c0d412"
    engine.dispose()


def test_legacy_create_all_database_is_adopted_and_upgraded(tmp_path, monkeypatch):
    engine = _use_database(tmp_path / "legacy.db", monkeypatch)
    Base.metadata.create_all(engine)
    with engine.begin() as connection:
        connection.exec_driver_sql("DROP TABLE admin_users")
        connection.exec_driver_sql("DROP TABLE site_endpoint_checks")
        connection.exec_driver_sql("DROP TABLE source_site_links")
        connection.exec_driver_sql("DROP TABLE site_endpoints")

    db_module.init_db()
    inspector = inspect(engine)
    tables = set(inspector.get_table_names())
    assert {
        "admin_users", "site_endpoints", "source_site_links", "site_endpoint_checks",
    }.issubset(tables)
    with engine.connect() as connection:
        version = connection.exec_driver_sql("SELECT version_num FROM alembic_version").scalar_one()
    assert version == "e2f6a8c0d412"
    engine.dispose()


def test_legacy_adoption_repairs_indexes_on_latest_migration_tables(tmp_path, monkeypatch):
    engine = _use_database(tmp_path / "legacy-index.db", monkeypatch)
    Base.metadata.create_all(engine)
    with engine.begin() as connection:
        connection.exec_driver_sql("DROP INDEX ix_site_endpoints_status")
        connection.exec_driver_sql("DROP INDEX ix_admin_users_role")

    db_module.init_db()
    inspector = inspect(engine)
    endpoint_indexes = {item["name"] for item in inspector.get_indexes("site_endpoints")}
    admin_indexes = {item["name"] for item in inspector.get_indexes("admin_users")}
    assert "ix_site_endpoints_status" in endpoint_indexes
    assert "ix_admin_users_role" in admin_indexes
    engine.dispose()


def test_legacy_schema_rejects_column_type_and_nullability_drift(tmp_path, monkeypatch):
    engine = _use_database(tmp_path / "legacy-column-drift.db", monkeypatch)
    Base.metadata.create_all(engine)
    with engine.begin() as connection:
        connection.exec_driver_sql("ALTER TABLE admin_users RENAME TO admin_users_original")
        connection.exec_driver_sql(
            """
            CREATE TABLE admin_users (
                id INTEGER PRIMARY KEY,
                username VARCHAR(80) NULL UNIQUE,
                token_hash VARCHAR(64) NOT NULL UNIQUE,
                role INTEGER NOT NULL,
                is_active BOOLEAN NOT NULL,
                created_at DATETIME NOT NULL,
                updated_at DATETIME NOT NULL
            )
            """
        )
        connection.exec_driver_sql("DROP TABLE admin_users_original")

    gaps = db_module._schema_gaps(skip_latest_indexes=True)
    assert any("admin_users.role 类型不匹配" in gap for gap in gaps)
    assert any("admin_users.username NULL 约束不匹配" in gap for gap in gaps)
    engine.dispose()
