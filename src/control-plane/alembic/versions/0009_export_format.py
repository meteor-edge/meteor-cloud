"""Data exports: file format (Parquet or gzipped CSV).

Revision ID: 0009_export_format
Revises: 0008_export_columns
Create Date: 2026-12-21 19:30:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0009_export_format"
down_revision: str | Sequence[str] | None = "0008_export_columns"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("data_exports", sa.Column("format", sa.String(16), nullable=False, server_default="parquet"))


def downgrade() -> None:
    op.drop_column("data_exports", "format")
