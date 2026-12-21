"""Data exports: generation, raised by a re-export so older worker reports are ignored.

Revision ID: 0007_export_generation
Revises: 0006_data_exports
Create Date: 2026-12-21 14:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0007_export_generation"
down_revision: str | Sequence[str] | None = "0006_data_exports"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("data_exports", sa.Column("generation", sa.Integer(), nullable=False, server_default="0"))


def downgrade() -> None:
    op.drop_column("data_exports", "generation")
