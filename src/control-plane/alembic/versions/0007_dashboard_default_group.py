"""A dashboard can open on a device group or on all devices.

Revision ID: 0007_dashboard_default_group
Revises: 0006_dashboards
Create Date: 2026-12-25 18:30:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0007_dashboard_default_group"
down_revision: str | Sequence[str] | None = "0006_dashboards"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

FOREIGN_KEY = "fk_dashboards_default_device_group_id_device_groups"


def upgrade() -> None:
    op.add_column("dashboards", sa.Column("default_device_group_id", sa.UUID(), nullable=True))
    op.create_foreign_key(
        FOREIGN_KEY, "dashboards", "device_groups", ["default_device_group_id"], ["id"], ondelete="SET NULL"
    )
    op.add_column(
        "dashboards", sa.Column("default_all_devices", sa.Boolean(), server_default=sa.text("false"), nullable=False)
    )


def downgrade() -> None:
    op.drop_column("dashboards", "default_all_devices")
    op.drop_constraint(FOREIGN_KEY, "dashboards", type_="foreignkey")
    op.drop_column("dashboards", "default_device_group_id")
