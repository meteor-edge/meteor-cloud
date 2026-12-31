"""Artifact domain model.

An artifact is an immutable, versioned, deployable unit (OS image, firmware, container,
compose bundle, …). Only metadata lives in PostgreSQL. The content is exactly one
``source``: a file in object storage under ``storage_key``, or a container image pinned
by digest (``image_ref`` / ``image_digest``). Kinds a device installs as a workload carry
their install ``spec`` (see ``app.artifacts.kinds``).
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    String,
    Table,
    Text,
    func,
    text,
)
from sqlalchemy import false as sa_false
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.artifacts.kinds import ArtifactKind, ArtifactSource
from app.core.models import Base, TimestampMixin, UUIDPrimaryKeyMixin
from app.devices.models import DeviceType

# Metadata of an artifact in MeteorHub's organization (app/hub/home.py): the hub app it is a version of.
# It has parts only the hub's install fills in, so it is installed from there and not deployed by itself.
HUB_SLUG = "hub_slug"
# On an artifact MeteorCloud added there: the version of the app it holds.
HUB_SHIPPED = "hub_shipped"


class Artifact(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "artifacts"

    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
    )
    # Device types this artifact is for (an OS image often fits several boards).
    # None: not hardware-specific.
    device_types: Mapped[list[DeviceType]] = relationship(
        secondary=lambda: artifact_device_types,
        lazy="selectin",
        order_by=lambda: DeviceType.name,
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    version: Mapped[str] = mapped_column(String(64), nullable=False)
    # Stored as VARCHAR (not a native PG enum) so new kinds need no ALTER TYPE.
    kind: Mapped[ArtifactKind] = mapped_column(
        Enum(
            ArtifactKind,
            name="artifact_kind",
            native_enum=False,
            length=32,
            values_callable=lambda enum_cls: [item.value for item in enum_cls],
        ),
        nullable=False,
    )
    description: Mapped[str | None] = mapped_column(Text, nullable=True)

    source: Mapped[ArtifactSource] = mapped_column(
        Enum(
            ArtifactSource,
            name="artifact_source",
            native_enum=False,
            length=32,
            values_callable=lambda enum_cls: [item.value for item in enum_cls],
        ),
        nullable=False,
        default=ArtifactSource.FILE,
        server_default=ArtifactSource.FILE.value,
    )
    # Install defaults for kinds in app.artifacts.kinds.SPEC_MODELS; None until one is given.
    # Like the content, it does not change after creation: a change is a new version.
    spec: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)

    # What people read and fill in: README, icon, labelled settings (app.artifacts.app_page). Not
    # content, so it can change. Loaded only where it is used: a list does not need every README.
    app_page: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True, deferred=True)

    # source "file": the stored bytes.
    file_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    content_type: Mapped[str | None] = mapped_column(String(255), nullable=True)
    storage_key: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    # Bytes of the file, or of the image (compressed layers and config) for image sources.
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    checksum_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)

    # source "registry_image" / "external_image": "registry/repository:tag" and its manifest digest.
    image_ref: Mapped[str | None] = mapped_column(String(512), nullable=True)
    image_digest: Mapped[str | None] = mapped_column(String(71), nullable=True)
    # source "registry_image": when the tag was pushed again with other content. The row stays a
    # deployable version and rollback target (pinned by digest); the tag's new content is a new row.
    tag_moved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # OCI platforms of an image ({"os": "linux", "architecture": "arm64", ...}); empty for files.
    platforms: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB,
        nullable=False,
        default=list,
        server_default="[]",
    )

    metadata_: Mapped[dict[str, Any]] = mapped_column(
        "metadata",
        JSONB,
        nullable=False,
        default=dict,
        server_default="{}",
    )
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    # MeteorHub: the catalog app and its catalog version this stack was rendered from
    # (app/hub/). Such artifacts are hidden from the Artifacts list; the hub manages them.
    hub_app: Mapped[str | None] = mapped_column(String(64), nullable=True)
    hub_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # OS images only: listed and downloadable without login (GET /api/v1/os-images), for Meteor Imager.
    published: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=sa_false())

    __table_args__ = (
        CheckConstraint("NOT published OR kind = 'os_image'", name="ck_artifacts_published_os_image"),
        # Exactly one source: a file has its bytes, an image its reference and no file.
        CheckConstraint(
            "source <> 'file' OR (storage_key IS NOT NULL AND file_name IS NOT NULL AND checksum_sha256 IS NOT NULL)",
            name="ck_artifacts_file_source",
        ),
        CheckConstraint(
            "source = 'file' OR (image_ref IS NOT NULL AND storage_key IS NULL AND kind IN ('docker', 'os_update'))",
            name="ck_artifacts_image_source",
        ),
        # Images in our own registry are always pinned; another registry may not tell us the digest.
        CheckConstraint(
            "source <> 'registry_image' OR image_digest IS NOT NULL",
            name="ck_artifacts_registry_image_digest",
        ),
        # Duplicates (same kind, name and version on a shared device type) are refused in the
        # service; this index only makes that lookup fast.
        Index(
            "ix_artifacts_org_kind_name_version",
            "organization_id",
            "kind",
            func.lower(name),
            func.lower(version),
        ),
        # One artifact per pushed tag and digest in the organization's registry, per kind: a
        # Kairos OS image can also be an os_update version with the same tag.
        Index(
            "uq_artifacts_registry_image",
            "organization_id",
            "kind",
            func.lower(name),
            func.lower(version),
            "image_digest",
            unique=True,
            postgresql_where=text("source = 'registry_image'"),
        ),
        # Versions made with a changed spec share their source version's object.
        Index("ix_artifacts_storage_key", "storage_key"),
        Index("ix_artifacts_organization_id", "organization_id"),
        Index("ix_artifacts_org_kind", "organization_id", "kind"),
        Index(
            "ix_artifacts_org_hub_app",
            "organization_id",
            "hub_app",
            postgresql_where=text("hub_app IS NOT NULL"),
        ),
    )

    @property
    def device_type_ids(self) -> list[uuid.UUID]:
        return [device_type.id for device_type in self.device_types]

    @property
    def device_type_id(self) -> uuid.UUID | None:
        """The only device type, for clients from before artifacts could have several."""
        return self.device_types[0].id if len(self.device_types) == 1 else None


artifact_device_types = Table(
    "artifact_device_types",
    Base.metadata,
    Column("artifact_id", UUID(as_uuid=True), ForeignKey("artifacts.id", ondelete="CASCADE"), primary_key=True),
    # RESTRICT: a device type that artifacts are built for cannot be deleted.
    Column("device_type_id", UUID(as_uuid=True), ForeignKey("device_types.id", ondelete="RESTRICT"), primary_key=True),
    Index("ix_artifact_device_types_device_type_id", "device_type_id"),
)
