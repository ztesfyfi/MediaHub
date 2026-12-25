"""Register verified JAR/Python provider artifacts.

Revision ID: b8c2d4e6f810
Revises: a7c1e4f92b60
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "b8c2d4e6f810"
down_revision: Union[str, None] = "a7c1e4f92b60"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "provider_artifacts",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("source_id", sa.Integer(), sa.ForeignKey("sources.id", ondelete="CASCADE"), nullable=False),
        sa.Column("runtime", sa.String(12), nullable=False),
        sa.Column("version", sa.String(40), nullable=False),
        sa.Column("entry", sa.String(120), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("capabilities", sa.JSON(), nullable=False),
        sa.Column("timeout_seconds", sa.Float(), nullable=False, server_default="12"),
        sa.Column("protocol", sa.String(40), nullable=False, server_default="mediahub-provider-v1"),
        sa.Column("verified", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("verification_message", sa.String(500), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("source_id", "runtime", "version", name="uq_provider_artifact_source_runtime_version"),
    )
    op.create_index("ix_provider_artifacts_source_id", "provider_artifacts", ["source_id"])
    op.create_index("ix_provider_artifacts_runtime", "provider_artifacts", ["runtime"])
    op.create_index("ix_provider_artifacts_verified", "provider_artifacts", ["verified"])
    op.create_index("ix_provider_artifacts_enabled", "provider_artifacts", ["enabled"])


def downgrade() -> None:
    op.drop_table("provider_artifacts")
