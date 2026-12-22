"""AI assistant: whether the last request to the provider worked.

Revision ID: 0003_assistant_connected
Revises: 0002_assistant
Create Date: 2026-12-22 15:20:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0003_assistant_connected"
down_revision: str | Sequence[str] | None = "0002_assistant"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("assistant_settings", sa.Column("connected", sa.Boolean(), nullable=True))


def downgrade() -> None:
    op.drop_column("assistant_settings", "connected")
