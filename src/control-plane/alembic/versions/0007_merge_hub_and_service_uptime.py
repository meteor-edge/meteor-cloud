"""Join the MeteorHub migrations and the service uptime one: both follow 0004.

Changes nothing itself, so a database on either branch upgrades to the same place.

Revision ID: 0007_merge_hub_and_uptime
Revises: 0006_merge_hub_and_auto_apps, 0005_service_uptime
Create Date: 2026-12-25 12:00:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

revision: str = "0007_merge_hub_and_uptime"
down_revision: str | Sequence[str] | None = ("0006_merge_hub_and_auto_apps", "0005_service_uptime")
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
