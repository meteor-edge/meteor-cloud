"""The apps a device group should have."""

from __future__ import annotations

import uuid

from sqlalchemy import ForeignKey, Index, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.models import Base, TimestampMixin, UUIDPrimaryKeyMixin


class DeviceGroupApp(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """One app on a group's list: the version and settings of a Deploy.

    The list only says what the group's devices should have. Nothing is installed from it until a
    person asks for it.
    """

    __tablename__ = "device_group_apps"
    __table_args__ = (
        UniqueConstraint("device_group_id", "workload_key", name="uq_device_group_apps_group_workload"),
        Index("ix_device_group_apps_organization_id", "organization_id"),
        Index("ix_device_group_apps_deployment_id", "deployment_id"),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    device_group_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("device_groups.id", ondelete="CASCADE"), nullable=False
    )
    workload_key: Mapped[str] = mapped_column(String(255), nullable=False)
    # Where the version, the settings and the secrets come from.
    deployment_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("deployments.id", ondelete="CASCADE"), nullable=False
    )
    # What the list had before: it goes back to this when the Deploy is cancelled or rolled back.
    previous_deployment_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("deployments.id", ondelete="SET NULL"), nullable=True
    )
    added_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
