"""The apps a device group should have.

Empty at first: what older Deploys were sent to is a list of devices, not what a group should have.

Revision ID: 0009_device_group_apps
Revises: 0008_hub_from_artifacts
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0009_device_group_apps"
down_revision = "0008_hub_from_artifacts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    uuid = postgresql.UUID(as_uuid=True)
    now = sa.text("now()")
    op.create_table(
        "device_group_apps",
        sa.Column("id", uuid, primary_key=True),
        sa.Column("organization_id", uuid, sa.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("device_group_id", uuid, sa.ForeignKey("device_groups.id", ondelete="CASCADE"), nullable=False),
        sa.Column("workload_key", sa.String(255), nullable=False),
        sa.Column("deployment_id", uuid, sa.ForeignKey("deployments.id", ondelete="CASCADE"), nullable=False),
        sa.Column("previous_deployment_id", uuid, sa.ForeignKey("deployments.id", ondelete="SET NULL"), nullable=True),
        sa.Column("added_by_user_id", uuid, sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=now, nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=now, nullable=False),
        sa.UniqueConstraint("device_group_id", "workload_key", name="uq_device_group_apps_group_workload"),
    )
    op.create_index("ix_device_group_apps_organization_id", "device_group_apps", ["organization_id"])
    op.create_index("ix_device_group_apps_deployment_id", "device_group_apps", ["deployment_id"])


def downgrade() -> None:
    op.drop_table("device_group_apps")
