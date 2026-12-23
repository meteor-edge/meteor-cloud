"""MeteorHub rows: the per-organization logins of the device's local broker, and the apps
platform admins published."""

from __future__ import annotations

import uuid

from sqlalchemy import Boolean, ForeignKey, Integer, LargeBinary, String, UniqueConstraint, false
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
    """A MeteorHub app a platform admin published: the app folder (``app.toml``, ``README.md``,
    ``LICENSE.md``, ``icon.svg``, ``files/``) as the ``.tar.gz`` they uploaded, current version only.

    Installed copies are organization artifacts already rendered, so they keep running when
    the app gets a new version or is unlisted. ``listed`` off: no new installs.
    """

    __tablename__ = "hub_published_apps"

    slug: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    version: Mapped[str] = mapped_column(String(64), nullable=False)
    title: Mapped[str] = mapped_column(String(80), nullable=False)
    archive: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    checksum_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    listed: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=false(), default=True)
    published_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
