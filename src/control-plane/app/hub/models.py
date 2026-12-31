"""MeteorHub rows: the per-organization logins of the device's local broker, and which artifact
each app of the hub comes from."""

from __future__ import annotations

import uuid

from sqlalchemy import Boolean, ForeignKey, LargeBinary, String, UniqueConstraint, false
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.models import Base, TimestampMixin, UUIDPrimaryKeyMixin


class HubLocalLogin(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """The password of one catalog app's login on the local broker (``local_bus.user``).

    One per organization, the same on every device: the broker's password file holds every
    login, so installing one more app never changes the broker. Sealed (app.core.secretbox).
    """

    __tablename__ = "hub_local_logins"

    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
    )
    username: Mapped[str] = mapped_column(String(64), nullable=False)
    sealed_password: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)

    __table_args__ = (UniqueConstraint("organization_id", "username", name="uq_hub_local_logins_org_username"),)


class HubPublishedApp(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """One app of MeteorHub: the artifact version it is offered from, and whether it is offered.

    An app that comes with MeteorCloud is read from ``catalog/`` and has no ``archive``. A version
    somebody made has the app folder the install code reads (app/hub/from_artifact.py), written from
    the artifact when it was ticked: later changes of the artifact do not reach devices by themselves.
    Installed copies are organization artifacts already rendered, so they keep running when the app
    gets a new version or is unticked. ``listed`` off: no new installs.
    """

    __tablename__ = "hub_published_apps"

    slug: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    version: Mapped[str] = mapped_column(String(64), nullable=False)
    title: Mapped[str] = mapped_column(String(80), nullable=False)
    archive: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    checksum_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    listed: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=false(), default=True)
    # The version of the app that MeteorCloud added as an artifact last (app/hub/home.py).
    shipped_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # Published from an upload before apps came from artifacts, and not made an artifact yet.
    from_upload: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=false(), default=False)
    # The artifact version in the hub's organization.
    artifact_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("artifacts.id", ondelete="SET NULL"), nullable=True, index=True
    )
    # Copied from another organization: from which one, and from which of its artifact versions.
    source_organization_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="SET NULL"), nullable=True, index=True
    )
    source_artifact_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("artifacts.id", ondelete="SET NULL"), nullable=True, index=True
    )
    published_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
