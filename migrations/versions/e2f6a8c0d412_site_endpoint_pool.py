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


def upgrade() -> None:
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
    op.create_index("ix_site_endpoints_identity_key", "site_endpoints", ["identity_key"])
    op.create_index("ix_site_endpoints_api_kind", "site_endpoints", ["api_kind"])
    op.create_index("ix_site_endpoints_site_type", "site_endpoints", ["site_type"])
    op.create_index("ix_site_endpoints_searchable", "site_endpoints", ["searchable"])
    op.create_index("ix_site_endpoints_status", "site_endpoints", ["status"])
    op.create_index("ix_site_endpoints_last_check_status", "site_endpoints", ["last_check_status"])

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
    op.create_index("ix_source_site_links_source_id", "source_site_links", ["source_id"])
    op.create_index("ix_source_site_links_site_id", "source_site_links", ["site_id"])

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
    op.create_index("ix_site_endpoint_checks_site_id", "site_endpoint_checks", ["site_id"])
    op.create_index("ix_site_endpoint_checks_status", "site_endpoint_checks", ["status"])


def downgrade() -> None:
    op.drop_table("site_endpoint_checks")
    op.drop_table("source_site_links")
    op.drop_table("site_endpoints")
