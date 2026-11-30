"""A/B OS updates: the phase of the update a device reports (docs/fleet/os-updates.md).

Revision ID: 0010_os_update_phase
Revises: 0009_release_secrets
Create Date: 2026-11-30 12:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0010_os_update_phase"
down_revision: str | Sequence[str] | None = "0009_release_secrets"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("device_software", sa.Column("phase", sa.String(32), nullable=True))


def downgrade() -> None:
    op.drop_column("device_software", "phase")
