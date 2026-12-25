"""Join the MeteorHub migrations with alerts of combined devices.

Revision ID: 0010_merge_hub_combined_alerts
Revises: 0009_merge_hub_dashboard_group, 0008_combined_alerts
Create Date: 2026-12-25 21:15:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

revision: str = "0010_merge_hub_combined_alerts"
down_revision: str | Sequence[str] | None = ("0009_merge_hub_dashboard_group", "0008_combined_alerts")
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
