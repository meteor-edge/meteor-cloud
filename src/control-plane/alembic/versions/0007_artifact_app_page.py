"""Artifacts: the app page (README, icon, summary, labelled settings, web page port).

Revision ID: 0007_artifact_app_page
Revises: 0006_merge_hub_and_auto_apps
Create Date: 2026-12-27 17:30:00.000000

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0007_artifact_app_page"
down_revision: str | Sequence[str] | None = "0006_merge_hub_and_auto_apps"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("artifacts", sa.Column("app_page", postgresql.JSONB(astext_type=sa.Text()), nullable=True))


def downgrade() -> None:
    op.drop_column("artifacts", "app_page")
