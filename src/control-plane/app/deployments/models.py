"""Deployment campaign history (a Deploy click) and per-device progress."""

from __future__ import annotations

import enum
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, ForeignKey, Index, Integer, LargeBinary, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.models import Base, TimestampMixin, UUIDPrimaryKeyMixin


class DeploymentStatus(enum.StrEnum):
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    CANCELLED = "cancelled"
    FAILED = "failed"
    # Phased/batched rollout stopped activating new devices (rollout.state.paused_reason).
    PAUSED = "paused"


class DeploymentDeviceStatus(enum.StrEnum):
    PENDING = "pending"
    QUEUED = "queued"
    UPDATING = "updating"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    SKIPPED = "skipped"
    # Activated but no report within rollout.pending_timeout_seconds.
    TIMED_OUT = "timed_out"


class Deployment(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "deployments"

    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
    )
    # What is installed: an artifact version. It cannot be deleted while a Deploy uses it, so a
    # rollback to this Deploy always finds it.
    artifact_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("artifacts.id", ondelete="RESTRICT"),
        nullable=False,
    )
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    workload_key: Mapped[str] = mapped_column(String(255), nullable=False)
    # The settings devices install with: the artifact's defaults, the Deploy's overrides on top,
    # images pinned by digest. Never changes; it is what each device's desired software is signed with.
    spec: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict, server_default="{}")
    # What the operator changed against the artifact's defaults (shown in the console).
    overrides: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict, server_default="{}")
    name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    target: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
        default=dict,
        server_default="{}",
    )
    rollout: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
        default=dict,
        server_default='{"strategy": "immediate"}',
    )
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=DeploymentStatus.IN_PROGRESS.value,
        server_default=DeploymentStatus.IN_PROGRESS.value,
    )
    # Which execution engine ran this Deploy (native, mender, …).
    provider: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="native",
        server_default="native",
    )
    # Vendor-side id when provider is external (e.g. Mender deployment id).
    provider_ref: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    rollback_of_deployment_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("deployments.id", ondelete="SET NULL"),
        nullable=True,
    )
    # When an Uninstall removed this Deploy from its devices; rollback and retry are refused after.
    uninstalled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        Index("ix_deployments_organization_id", "organization_id"),
        Index("ix_deployments_org_status", "organization_id", "status"),
        Index("ix_deployments_artifact_id", "artifact_id"),
        Index("ix_deployments_provider_ref", "provider", "provider_ref"),
    )


class DeploymentDevice(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "deployment_devices"

    deployment_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("deployments.id", ondelete="CASCADE"),
        nullable=False,
    )
    device_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("devices.id", ondelete="CASCADE"),
        nullable=False,
    )
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=DeploymentDeviceStatus.PENDING.value,
        server_default=DeploymentDeviceStatus.PENDING.value,
    )
    # The Deploy the device's workload pointed at before this one: what a rollback restores.
    previous_deployment_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("deployments.id", ondelete="SET NULL"),
        nullable=True,
    )
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    # When desired software was written for this device (null while queued or skipped).
    activated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # device_software.desired_revision this Deploy wrote; cancel only undoes a write it still owns.
    desired_revision: Mapped[int | None] = mapped_column(Integer, nullable=True)

    __table_args__ = (
        UniqueConstraint("deployment_id", "device_id", name="uq_deployment_devices_deployment_device"),
        Index("ix_deployment_devices_deployment_id", "deployment_id"),
        Index("ix_deployment_devices_device_id", "device_id"),
        Index("ix_deployment_devices_deployment_status", "deployment_id", "status"),
    )


class DeploymentSecret(Base, TimestampMixin):
    """One encrypted environment value of a Deploy (``spec.secret_env`` lists the names)."""

    __tablename__ = "deployment_secrets"

    deployment_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("deployments.id", ondelete="CASCADE"), primary_key=True
    )
    name: Mapped[str] = mapped_column(String(128), primary_key=True)
    sealed_value: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
