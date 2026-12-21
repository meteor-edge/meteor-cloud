"""Data exports: typed columns from payload fields, hashed (PII) columns, optional raw payload.

Revision ID: 0008_export_columns
Revises: 0007_export_generation
Create Date: 2026-12-21 16:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0008_export_columns"
down_revision: str | Sequence[str] | None = "0007_export_generation"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "data_exports",
        sa.Column("columns", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
    )
    op.add_column("data_exports", sa.Column("include_data", sa.Boolean(), nullable=False, server_default=sa.true()))
    op.add_column("data_exports", sa.Column("hash_salt", sa.String(64), nullable=False, server_default=""))
    # Existing exports get their own salt now, so hashes never change once written.
    op.execute("UPDATE data_exports SET hash_salt = replace(gen_random_uuid()::text, '-', '') WHERE hash_salt = ''")


def downgrade() -> None:
    op.drop_column("data_exports", "hash_salt")
    op.drop_column("data_exports", "include_data")
    op.drop_column("data_exports", "columns")
