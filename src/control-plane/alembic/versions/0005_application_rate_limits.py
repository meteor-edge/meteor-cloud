"""Per-application rate limits for data sent to the data plane.

Revision ID: 0005_application_rate_limits
Revises: 0004_device_type_catalog
Create Date: 2026-12-18 15:00:00.000000

NULL means the data plane's default (DATAPLANE_RATE_LIMIT_PER_SECOND / _BURST).
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0005_application_rate_limits"
down_revision: str | Sequence[str] | None = "0004_device_type_catalog"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("applications", sa.Column("rate_limit_per_second", sa.Integer(), nullable=True))
    op.add_column("applications", sa.Column("rate_limit_burst", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column("applications", "rate_limit_burst")
    op.drop_column("applications", "rate_limit_per_second")
