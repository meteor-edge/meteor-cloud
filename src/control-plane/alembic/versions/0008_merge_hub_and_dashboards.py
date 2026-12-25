"""Join the MeteorHub migrations and the dashboards one: both follow 0005_service_uptime.

Changes nothing itself, so a database on either branch upgrades to the same place.

Revision ID: 0008_merge_hub_and_dashboards
Revises: 0007_merge_hub_and_uptime, 0006_dashboards
Create Date: 2026-12-25 17:00:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

revision: str = "0008_merge_hub_and_dashboards"
down_revision: str | Sequence[str] | None = ("0007_merge_hub_and_uptime", "0006_dashboards")
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
