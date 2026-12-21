"""Data exports: an organization's app data written as Parquet files to its own bucket.

A destination is where files go (an S3-compatible bucket and its keys). An export
says what goes there (applications, streams) and how often (hourly or daily). The
data plane's export-worker runs active exports (docs/data-plane/exports.md).
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.models import Base, TimestampMixin, UUIDPrimaryKeyMixin

EXPORT_STATES = ("draft", "active", "paused", "failing")
EXPORT_SCHEDULES = ("hourly", "daily")


class ExportDestination(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """An S3-compatible bucket owned by the customer. The secret key is sealed and never returned."""

    __tablename__ = "export_destinations"
    __table_args__ = (
        UniqueConstraint("organization_id", "name", name="uq_export_destinations_org_name"),
        Index("ix_export_destinations_organization_id", "organization_id"),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False, default="s3", server_default="s3")
    endpoint_url: Mapped[str] = mapped_column(String(2048), nullable=False)
    region: Mapped[str] = mapped_column(String(64), nullable=False)
    bucket: Mapped[str] = mapped_column(String(63), nullable=False)
    prefix: Mapped[str] = mapped_column(String(512), nullable=False, default="", server_default="")
    # Path-style URLs (endpoint/bucket/key): MinIO, Ceph and most self-hosted stores need them.
    path_style: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("false"))
    access_key_id: Mapped[str] = mapped_column(String(256), nullable=False)
    # AES-GCM sealed (app.core.secretbox), context "export-destination:<id>".
    secret_sealed: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    last_tested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_test_ok: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    last_test_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )


class DataExport(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """What is exported to a destination, how often, and how far the worker got."""

    __tablename__ = "data_exports"
    __table_args__ = (
        UniqueConstraint("organization_id", "name", name="uq_data_exports_org_name"),
        Index("ix_data_exports_organization_id", "organization_id"),
        Index("ix_data_exports_destination_id", "destination_id"),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    destination_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("export_destinations.id", ondelete="RESTRICT"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    # Empty = every application of the organization.
    application_ids: Mapped[list[Any]] = mapped_column(JSONB, nullable=False, default=list, server_default="[]")
    # Stream patterns (app.applications.streams); empty = every stream.
    streams: Mapped[list[Any]] = mapped_column(JSONB, nullable=False, default=list, server_default="[]")
    schedule: Mapped[str] = mapped_column(String(16), nullable=False, default="hourly", server_default="hourly")
    # parquet | csv (gzipped, header row).
    format: Mapped[str] = mapped_column(String(16), nullable=False, default="parquet", server_default="parquet")
    # Typed columns from payload fields ([{name, path, type, hash}]) and whether the raw payload goes too.
    columns: Mapped[list[Any]] = mapped_column(JSONB, nullable=False, default=list, server_default="[]")
    include_data: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default=text("true"))
    # Salt of hashed columns (not a credential: it only keeps hashes from being looked up in public tables).
    hash_salt: Mapped[str] = mapped_column(String(64), nullable=False, default="", server_default="")
    state: Mapped[str] = mapped_column(String(16), nullable=False, default="draft", server_default="draft")
    # First data to export (received at or after). Older than retention = what is still stored.
    start_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    # Everything received before this is exported (end of the last finished window).
    exported_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Raised by a re-export (watermark moved back); worker reports from an older generation are ignored.
    generation: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_error_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    rows_total: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0, server_default="0")
    bytes_total: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0, server_default="0")
    files_total: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0, server_default="0")
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
