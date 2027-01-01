"""MeteorHub rows: the per-organization logins of the device's local broker."""

from __future__ import annotations

import uuid

from sqlalchemy import ForeignKey, LargeBinary, String, UniqueConstraint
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
