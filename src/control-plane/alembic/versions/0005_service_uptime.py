"""Service uptime, incidents and alert channels for the System health page.

Revision ID: 0005_service_uptime
Revises: 0004_auto_apps_publish_any
Create Date: 2026-12-25 11:00:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0005_service_uptime"
down_revision: str | Sequence[str] | None = "0004_auto_apps_publish_any"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "service_uptime_hours",
        sa.Column("service_key", sa.String(40), primary_key=True),
        sa.Column("hour", sa.DateTime(timezone=True), primary_key=True),
        sa.Column("working", sa.Integer(), nullable=False),
        sa.Column("total", sa.Integer(), nullable=False),
    )
    op.create_table(
        "service_incidents",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("service_key", sa.String(40), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_service_incidents_started_at", "service_incidents", ["started_at"])
    op.create_table(
        "service_monitor_state",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=False),
        sa.Column("last_check_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("waiting", postgresql.JSONB(), server_default="[]", nullable=False),
    )
    op.create_table(
        "service_alert_channels",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("label", sa.String(2048), nullable=False),
        sa.Column("target_sealed", sa.LargeBinary(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("service_alert_channels")
    op.drop_table("service_monitor_state")
    op.drop_table("service_incidents")
    op.drop_table("service_uptime_hours")
