"""Deploy straight from artifacts; releases are removed (issue #165, PR C).

A Deploy now names an artifact version and keeps the settings devices install with (the
artifact's defaults with the Deploy's overrides on top). Device software points at Deploys.
Release secrets become Deploy secrets.

There is no production data yet, so Deploy history and device software are cleared rather
than converted: devices get their software from new Deploys.

Revision ID: 0013_deploy_from_artifacts
Revises: 0012_registry_image_artifacts
Create Date: 2026-12-02 09:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0013_deploy_from_artifacts"
down_revision: str | Sequence[str] | None = "0012_registry_image_artifacts"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("UPDATE application_endpoints SET deployment_id = NULL")
    op.execute("DELETE FROM device_software")
    op.execute("DELETE FROM deployment_devices")
    op.execute("DELETE FROM deployments")

    op.drop_index("ix_device_software_desired_release_id", table_name="device_software")
    op.drop_column("device_software", "desired_release_id")
    op.drop_column("device_software", "installed_release_id")
    op.drop_column("deployment_devices", "previous_desired_release_id")
    op.drop_index("ix_deployments_release_id", table_name="deployments")
    op.drop_column("deployments", "release_id")
    op.drop_table("release_secrets")
    op.drop_table("releases")

    op.add_column(
        "deployments",
        sa.Column("artifact_id", sa.UUID(), sa.ForeignKey("artifacts.id", ondelete="RESTRICT"), nullable=False),
    )
    op.add_column("deployments", sa.Column("kind", sa.String(length=32), nullable=False))
    op.add_column("deployments", sa.Column("workload_key", sa.String(length=255), nullable=False))
    op.add_column(
        "deployments",
        sa.Column("spec", postgresql.JSONB(astext_type=sa.Text()), server_default="{}", nullable=False),
    )
    op.add_column(
        "deployments",
        sa.Column("overrides", postgresql.JSONB(astext_type=sa.Text()), server_default="{}", nullable=False),
    )
    op.create_index("ix_deployments_artifact_id", "deployments", ["artifact_id"])
    op.add_column(
        "deployment_devices",
        sa.Column(
            "previous_deployment_id", sa.UUID(), sa.ForeignKey("deployments.id", ondelete="SET NULL"), nullable=True
        ),
    )
    for column in ("desired_deployment_id", "installed_deployment_id"):
        op.add_column(
            "device_software",
            sa.Column(column, sa.UUID(), sa.ForeignKey("deployments.id", ondelete="SET NULL"), nullable=True),
        )
        op.create_index(f"ix_device_software_{column}", "device_software", [column])
    op.create_table(
        "deployment_secrets",
        sa.Column("deployment_id", sa.UUID(), nullable=False),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("sealed_value", sa.LargeBinary(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["deployment_id"], ["deployments.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("deployment_id", "name"),
    )


def downgrade() -> None:
    """Back to releases, empty: Deploy history and device software are cleared again."""
    op.execute("UPDATE application_endpoints SET deployment_id = NULL")
    op.execute("DELETE FROM device_software")
    op.execute("DELETE FROM deployment_devices")
    op.execute("DELETE FROM deployments")
    op.drop_table("deployment_secrets")
    for column in ("desired_deployment_id", "installed_deployment_id"):
        op.drop_index(f"ix_device_software_{column}", table_name="device_software")
        op.drop_column("device_software", column)
    op.drop_column("deployment_devices", "previous_deployment_id")
    op.drop_index("ix_deployments_artifact_id", table_name="deployments")
    for column in ("overrides", "spec", "workload_key", "kind", "artifact_id"):
        op.drop_column("deployments", column)

    op.create_table(
        "releases",
        sa.Column("organization_id", sa.UUID(), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("version", sa.String(length=64), nullable=False),
        sa.Column(
            "kind",
            sa.Enum("systemd", "docker", "docker_compose", name="release_kind", native_enum=False, length=32),
            nullable=False,
        ),
        sa.Column("artifact_id", sa.UUID(), nullable=True),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("spec", postgresql.JSONB(astext_type=sa.Text()), server_default="{}", nullable=False),
        sa.Column("created_by_user_id", sa.UUID(), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["artifact_id"], ["artifacts.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_releases_artifact_id", "releases", ["artifact_id"], unique=False)
    op.create_index("ix_releases_org_kind", "releases", ["organization_id", "kind"], unique=False)
    op.create_index("ix_releases_organization_id", "releases", ["organization_id"], unique=False)
    op.create_index(
        "uq_releases_org_kind_name_version",
        "releases",
        ["organization_id", "kind", sa.literal_column("lower(name)"), sa.literal_column("lower(version)")],
        unique=True,
    )
    op.create_table(
        "release_secrets",
        sa.Column(
            "release_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("releases.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("name", sa.String(128), primary_key=True),
        sa.Column("sealed_value", sa.LargeBinary(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.add_column(
        "deployments",
        sa.Column("release_id", sa.UUID(), sa.ForeignKey("releases.id", ondelete="RESTRICT"), nullable=False),
    )
    op.create_index("ix_deployments_release_id", "deployments", ["release_id"])
    op.add_column(
        "deployment_devices",
        sa.Column(
            "previous_desired_release_id",
            sa.UUID(),
            sa.ForeignKey("releases.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    for column in ("desired_release_id", "installed_release_id"):
        op.add_column(
            "device_software",
            sa.Column(column, sa.UUID(), sa.ForeignKey("releases.id", ondelete="SET NULL"), nullable=True),
        )
    op.create_index("ix_device_software_desired_release_id", "device_software", ["desired_release_id"])
