"""Alerts of rules that watch several devices as one: no device, but the devices' name.

Revision ID: 0008_combined_alerts
Revises: 0007_dashboard_default_group
Create Date: 2026-12-25 20:00:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0008_combined_alerts"
down_revision: str | Sequence[str] | None = "0007_dashboard_default_group"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

FOREIGN_KEY = "fk_alerts_device_group_id_device_groups"
INDEX = "uq_alerts_active_combined"


def upgrade() -> None:
    op.alter_column("alerts", "device_id", existing_type=sa.UUID(), nullable=True)
    op.add_column("alerts", sa.Column("subject", sa.String(length=250), nullable=True))
    op.add_column("alerts", sa.Column("device_group_id", sa.UUID(), nullable=True))
    op.create_foreign_key(FOREIGN_KEY, "alerts", "device_groups", ["device_group_id"], ["id"], ondelete="SET NULL")
    op.create_index(
        INDEX,
        "alerts",
        ["rule_id", "fingerprint"],
        unique=True,
        postgresql_where=sa.text("status <> 'resolved' AND device_id IS NULL"),
    )


def downgrade() -> None:
    op.drop_index(INDEX, table_name="alerts")
    op.drop_constraint(FOREIGN_KEY, "alerts", type_="foreignkey")
    op.drop_column("alerts", "device_group_id")
    op.drop_column("alerts", "subject")
    # An alert without a device has no place in the older schema.
    op.execute("DELETE FROM alerts WHERE device_id IS NULL")
    op.alter_column("alerts", "device_id", existing_type=sa.UUID(), nullable=False)
