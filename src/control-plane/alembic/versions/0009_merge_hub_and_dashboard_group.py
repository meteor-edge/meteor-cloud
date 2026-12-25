"""Join the MeteorHub version's migrations and the dashboards' default group.

Changes nothing itself.

Revision ID: 0009_merge_hub_dashboard_group
Revises: 0008_merge_hub_and_dashboards, 0007_dashboard_default_group
Create Date: 2026-12-25 18:40:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

revision: str = "0009_merge_hub_dashboard_group"
down_revision: str | Sequence[str] | None = ("0008_merge_hub_and_dashboards", "0007_dashboard_default_group")
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
