"""Join the MeteorHub migrations and the application permissions one: both follow 0003.

Changes nothing itself, so a database on either branch upgrades to the same place.

Revision ID: 0006_merge_hub_and_auto_apps
Revises: 0005_hub_published_apps, 0004_auto_apps_publish_any
Create Date: 2026-12-24 23:40:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

revision: str = "0006_merge_hub_and_auto_apps"
down_revision: str | Sequence[str] | None = ("0005_hub_published_apps", "0004_auto_apps_publish_any")
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
