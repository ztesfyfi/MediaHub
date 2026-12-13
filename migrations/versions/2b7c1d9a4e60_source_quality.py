"""Add source quality fields and richer probe observations.

Revision ID: 2b7c1d9a4e60
Revises: 105e1ba72f7d
"""
from typing import Sequence, Union
from alembic import op
import sqlalchemy as sa

revision: str = "2b7c1d9a4e60"
down_revision: Union[str, None] = "105e1ba72f7d"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

def upgrade() -> None:
    with op.batch_alter_table("sources") as batch_op:
        batch_op.add_column(sa.Column("quality_score", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("quality_tier", sa.String(length=20), nullable=False, server_default="unrated"))
        batch_op.add_column(sa.Column("duplicate_of", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("content_fingerprint", sa.String(length=64), nullable=True))
        batch_op.create_index("ix_sources_content_fingerprint", ["content_fingerprint"])
        batch_op.create_index("ix_sources_quality_score", ["quality_score"])
        batch_op.create_index("ix_sources_quality_tier", ["quality_tier"])
        batch_op.create_foreign_key("fk_sources_duplicate_of", "sources", ["duplicate_of"], ["id"])
    with op.batch_alter_table("source_checks") as batch_op:
        batch_op.add_column(sa.Column("site_count", sa.Integer(), nullable=False, server_default="0"))
        batch_op.add_column(sa.Column("searchable", sa.Boolean(), nullable=True))
        batch_op.add_column(sa.Column("detected_type", sa.String(length=32), nullable=True))

def downgrade() -> None:
    with op.batch_alter_table("source_checks") as batch_op:
        batch_op.drop_column("detected_type")
        batch_op.drop_column("searchable")
        batch_op.drop_column("site_count")
    with op.batch_alter_table("sources") as batch_op:
        batch_op.drop_constraint("fk_sources_duplicate_of", type_="foreignkey")
        batch_op.drop_index("ix_sources_quality_tier")
        batch_op.drop_index("ix_sources_quality_score")
        batch_op.drop_index("ix_sources_content_fingerprint")
        batch_op.drop_column("content_fingerprint")
        batch_op.drop_column("duplicate_of")
        batch_op.drop_column("quality_tier")
        batch_op.drop_column("quality_score")
