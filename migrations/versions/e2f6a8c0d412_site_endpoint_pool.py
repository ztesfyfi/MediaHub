"""Create the extracted site endpoint pool and probe history.

Revision ID: e2f6a8c0d412
Revises: d1e5f7a9b203
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "e2f6a8c0d412"
down_revision: Union[str, None] = "d1e5f7a9b203"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _ensure_indexes(table: str, indexes: tuple[tuple[str, list[str]], ...]) -> None:
    bind = op.get_bind()
    existing = {item["name"] for item in sa.inspect(bind).get_indexes(table)}
    for name, columns in indexes:
        if name not in existing:
            op.create_index(name, table, columns)


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    if not inspector.has_table("site_endpoints"):
        op.create_table(
            "site_endpoints",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("identity_key", sa.String(64), nullable=False),
            sa.Column("name", sa.String(200), nullable=False),
            sa.Column("site_key", sa.String(120), nullable=True),
            sa.Column("api", sa.Text(), nullable=False),
            sa.Column("api_kind", sa.String(16), nullable=False),
            sa.Column("site_type", sa.Integer(), nullable=False, server_default="-1"),
            sa.Column("searchable", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("quick_search", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("filterable", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("metadata_json", sa.JSON(), nullable=True),
            sa.Column("status", sa.String(20), nullable=False, server_default="pending"),
            sa.Column("last_check_level", sa.String(8), nullable=True),
            sa.Column("last_check_status", sa.String(20), nullable=True),
            sa.Column("last_http_status", sa.Integer(), nullable=True),
            sa.Column("last_response_ms", sa.Integer(), nullable=True),
            sa.Column("last_error", sa.String(500), nullable=True),
            sa.Column("last_checked_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("last_success_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("consecutive_failures", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.UniqueConstraint("identity_key", name="uq_site_endpoints_identity_key"),
        )

    if not inspector.has_table("source_site_links"):
        op.create_table(
            "source_site_links",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("source_id", sa.Integer(), sa.ForeignKey("sources.id", ondelete="CASCADE"), nullable=False),
            sa.Column("site_id", sa.Integer(), sa.ForeignKey("site_endpoints.id", ondelete="CASCADE"), nullable=False),
            sa.Column("source_site_key", sa.String(120), nullable=True),
            sa.Column("source_site_name", sa.String(200), nullable=True),
            sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
            sa.UniqueConstraint("source_id", "site_id", name="uq_source_site_link"),
        )

    if not inspector.has_table("site_endpoint_checks"):
        op.create_table(
            "site_endpoint_checks",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("site_id", sa.Integer(), sa.ForeignKey("site_endpoints.id", ondelete="CASCADE"), nullable=False),
            sa.Column("level", sa.String(8), nullable=False),
            sa.Column("status", sa.String(20), nullable=False),
            sa.Column("http_status", sa.Integer(), nullable=True),
            sa.Column("response_ms", sa.Integer(), nullable=True),
            sa.Column("content_type", sa.String(120), nullable=True),
            sa.Column("message", sa.String(500), nullable=True),
            sa.Column("checked_at", sa.DateTime(timezone=True), nullable=False),
        )

    _ensure_indexes("site_endpoints", (
        ("ix_site_endpoints_identity_key", ["identity_key"]),
        ("ix_site_endpoints_api_kind", ["api_kind"]),
        ("ix_site_endpoints_site_type", ["site_type"]),
        ("ix_site_endpoints_searchable", ["searchable"]),
        ("ix_site_endpoints_status", ["status"]),
        ("ix_site_endpoints_last_check_status", ["last_check_status"]),
    ))
    _ensure_indexes("source_site_links", (
        ("ix_source_site_links_source_id", ["source_id"]),
        ("ix_source_site_links_site_id", ["site_id"]),
    ))
    _ensure_indexes("site_endpoint_checks", (
        ("ix_site_endpoint_checks_site_id", ["site_id"]),
        ("ix_site_endpoint_checks_status", ["status"]),
    ))


def downgrade() -> None:
    op.drop_table("site_endpoint_checks")
    op.drop_table("source_site_links")
    op.drop_table("site_endpoints")
