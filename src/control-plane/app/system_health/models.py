"""What the service monitor remembers: uptime per hour, past problems, and whom to tell."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, Index, Integer, LargeBinary, String
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.models import Base, TimestampMixin, UUIDPrimaryKeyMixin


class ServiceUptimeHour(Base):
    """How many of an hour's checks a service passed. Checks while it was switched off are not counted."""

    __tablename__ = "service_uptime_hours"

    service_key: Mapped[str] = mapped_column(String(40), primary_key=True)
    hour: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    working: Mapped[int] = mapped_column(Integer, nullable=False)
    total: Mapped[int] = mapped_column(Integer, nullable=False)


class ServiceIncident(Base):
    """One time a service did not work. The monitor chooses the id: it also runs while the database is down."""

    __tablename__ = "service_incidents"
    __table_args__ = (Index("ix_service_incidents_started_at", "started_at"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    service_key: Mapped[str] = mapped_column(String(40), nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ServiceMonitorState(Base):
    """One row (id 1). A gap since the last check means the main server itself was not running."""

    __tablename__ = "service_monitor_state"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    last_check_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    # Messages that could not be delivered yet, so a restart does not lose them.
    waiting: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False, server_default="[]")


class ServiceAlertChannel(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """Where platform admins are told that a service failed or works again."""

    __tablename__ = "service_alert_channels"

    kind: Mapped[str] = mapped_column(String(16), nullable=False)  # email | telegram | slack | webhook
    # What the console shows: recipients, chat or host. Never the secret part.
    label: Mapped[str] = mapped_column(String(2048), nullable=False)
    # JSON with what delivery needs; URLs and bot tokens are posting credentials. AES-GCM sealed.
    target_sealed: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
