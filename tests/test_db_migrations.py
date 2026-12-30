from sqlalchemy import create_engine, inspect

from app import db as db_module
from app.db import Base


def _use_database(path, monkeypatch):
    engine = create_engine(
        f"sqlite:///{path}",
        connect_args={"check_same_thread": False, "timeout": 5},
    )
    monkeypatch.setattr(db_module, "engine", engine)
    return engine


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
    # Simulate a database created by earlier MediaHub versions before Alembic
    # was wired into startup. Existing application data tables remain intact.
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
