"""The device groups a silence was made with.

Revision ID: 0009_silence_device_groups
Revises: 0008_combined_alerts
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0009_silence_device_groups"
down_revision = "0008_combined_alerts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("alert_silences", sa.Column("device_group_ids", postgresql.JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("alert_silences", "device_group_ids")
