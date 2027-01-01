"""Organization-scoped artifact persistence (PostgreSQL adapter)."""

from __future__ import annotations

import uuid
from collections.abc import Collection

from sqlalchemy import ColumnElement, func, or_, select
from sqlalchemy.orm import Session, aliased

from app.artifacts.kinds import ArtifactKind, ArtifactSource
from app.artifacts.models import Artifact, artifact_device_types
from app.devices.models import Device


def _fits(device_type_id: uuid.UUID | None) -> ColumnElement[bool]:
    """A version for named device types fits only those types; one for none fits every device."""
    typed = select(artifact_device_types.c.artifact_id).where(artifact_device_types.c.artifact_id == Artifact.id)
    if device_type_id is None:
        return ~typed.exists()
    return or_(~typed.exists(), typed.where(artifact_device_types.c.device_type_id == device_type_id).exists())


class ArtifactRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def get(self, *, organization_id: uuid.UUID, artifact_id: uuid.UUID) -> Artifact | None:
        """Return an artifact in the organization, or None if it is absent."""
        statement = select(Artifact).where(
            Artifact.id == artifact_id,
            Artifact.organization_id == organization_id,
        )
        return self.session.scalar(statement)

    def list_published_os_images(self) -> list[Artifact]:
        """Published OS images of every organization, newest first."""
        statement = (
            select(Artifact)
            .where(Artifact.published.is_(True), Artifact.kind == ArtifactKind.OS_IMAGE)
            .order_by(Artifact.created_at.desc(), Artifact.id.asc())
        )
        return list(self.session.scalars(statement).all())

    def get_published_os_image(self, artifact_id: uuid.UUID) -> Artifact | None:
        """A published OS image by ID, or None (also for unpublished or other types)."""
        statement = select(Artifact).where(
            Artifact.id == artifact_id,
            Artifact.published.is_(True),
            Artifact.kind == ArtifactKind.OS_IMAGE,
        )
        return self.session.scalar(statement)

    def lock_names(self, *, organization_id: uuid.UUID) -> None:
        """Serialize artifact creation and device type changes in one organization until commit."""
        self.session.execute(
            select(func.pg_advisory_xact_lock(func.hashtextextended(f"artifacts:{organization_id}", 0)))
        )

    def find_duplicate(
        self,
        *,
        organization_id: uuid.UUID,
        device_type_ids: Collection[uuid.UUID],
        kind: ArtifactKind,
        name: str,
        version: str,
        exclude_id: uuid.UUID | None = None,
    ) -> Artifact | None:
        """Find an artifact with the same kind, name and version for one of these device types.

        Name and version comparisons ignore case. No device types matches only
        other artifacts without device types, rather than all of them.
        """
        has_types = select(artifact_device_types.c.artifact_id).where(
            artifact_device_types.c.artifact_id == Artifact.id
        )
        if device_type_ids:
            overlap = has_types.where(artifact_device_types.c.device_type_id.in_(device_type_ids)).exists()
        else:
            overlap = ~has_types.exists()
        statement = select(Artifact).where(
            Artifact.organization_id == organization_id,
            overlap,
            Artifact.kind == kind,
            func.lower(Artifact.name) == name.lower(),
            func.lower(Artifact.version) == version.lower(),
        )
        if exclude_id is not None:
            statement = statement.where(Artifact.id != exclude_id)
        return self.session.scalars(statement.limit(1)).first()

    def list_paginated(
        self,
        *,
        organization_id: uuid.UUID,
        kind: ArtifactKind | None = None,
        source: ArtifactSource | None = None,
        device_type_id: uuid.UUID | None = None,
        version: str | None = None,
        version_exact: bool = False,
        search: str | None = None,
        name: str | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[Artifact], int]:
        """Return a page of artifacts and the total number of matches.

        Pages are one-based and ordered newest first, then by ID. Kind, source and
        device type filters are exact (an artifact matches each of its device types);
        None omits a filter. Version and name/file-name search use case-insensitive SQL LIKE patterns, with
        surrounding wildcards; supplied percent and underscore remain wildcards. Name is an exact,
        case-insensitive match: with kind it lists the versions of one artifact. ``version_exact``
        matches the version exactly (case-insensitive) instead.
        """
        # MeteorHub's stacks are the hub's, not the organization's own uploads.
        statement = select(Artifact).where(Artifact.organization_id == organization_id, Artifact.hub_app.is_(None))
        if kind is not None:
            statement = statement.where(Artifact.kind == kind)
        if source is not None:
            statement = statement.where(Artifact.source == source)
        if device_type_id is not None:
            statement = statement.where(
                select(artifact_device_types.c.artifact_id)
                .where(
                    artifact_device_types.c.artifact_id == Artifact.id,
                    artifact_device_types.c.device_type_id == device_type_id,
                )
                .exists()
            )
        if name:
            statement = statement.where(func.lower(Artifact.name) == name.lower())
        if version and version_exact:
            statement = statement.where(func.lower(Artifact.version) == version.lower())
        elif version:
            statement = statement.where(func.lower(Artifact.version).like(f"%{version.lower()}%"))
        if search:
            pattern = f"%{search.lower()}%"
            statement = statement.where(
                or_(
                    func.lower(Artifact.name).like(pattern),
                    func.lower(Artifact.file_name).like(pattern),
                    func.lower(Artifact.image_ref).like(pattern),
                )
            )

        total = int(self.session.scalar(select(func.count()).select_from(statement.subquery())) or 0)
        statement = (
            statement.order_by(Artifact.created_at.desc(), Artifact.id.asc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        return list(self.session.scalars(statement).all()), total

    def list_packages(
        self,
        *,
        organization_id: uuid.UUID,
        kind: ArtifactKind | None = None,
        device_type_id: uuid.UUID | None = None,
        device: Device | None = None,
        search: str | None = None,
        name: str | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[tuple[Artifact, int, int]], int]:
        """A page of artifacts grouped by kind and name: (latest version, version count, all versions).

        The latest version is the newest upload. Packages are ordered by their latest upload,
        newest first. Filters apply to versions before grouping, so a device type filter counts
        only the versions for that device type; the last number counts every version of the
        artifact (what deleting it removes). ``device`` counts
        the versions its type can run. Name search is a case-insensitive LIKE; ``name`` is an
        exact, case-insensitive match (one artifact).
        """
        package = (Artifact.kind, func.lower(Artifact.name))
        ranked = select(
            Artifact.id.label("id"),
            func.row_number()
            .over(partition_by=package, order_by=(Artifact.created_at.desc(), Artifact.id.asc()))
            .label("rank"),
            func.count().over(partition_by=package).label("version_count"),
        ).where(Artifact.organization_id == organization_id, Artifact.hub_app.is_(None))
        if kind is not None:
            ranked = ranked.where(Artifact.kind == kind)
        if device_type_id is not None:
            ranked = ranked.where(
                select(artifact_device_types.c.artifact_id)
                .where(
                    artifact_device_types.c.artifact_id == Artifact.id,
                    artifact_device_types.c.device_type_id == device_type_id,
                )
                .exists()
            )
        if device is not None:
            ranked = ranked.where(_fits(device.device_type_id))
        if search:
            ranked = ranked.where(func.lower(Artifact.name).like(f"%{search.lower()}%"))
        if name:
            ranked = ranked.where(func.lower(Artifact.name) == name.lower())
        latest = ranked.subquery()
        total = int(self.session.scalar(select(func.count()).select_from(latest).where(latest.c.rank == 1)) or 0)
        other = aliased(Artifact)
        all_versions = (
            select(func.count(other.id))
            .where(
                other.organization_id == Artifact.organization_id,
                other.kind == Artifact.kind,
                func.lower(other.name) == func.lower(Artifact.name),
                other.hub_app.is_(None),
            )
            .correlate(Artifact)
            .scalar_subquery()
        )
        statement = (
            select(Artifact, latest.c.version_count, all_versions)
            .join(latest, latest.c.id == Artifact.id)
            .where(latest.c.rank == 1)
            .order_by(Artifact.created_at.desc(), Artifact.id.asc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        rows = self.session.execute(statement).all()
        return [(artifact, int(count), int(every)) for artifact, count, every in rows], total

    def newest_version(self, artifact: Artifact, *, device_type_id: uuid.UUID | None) -> Artifact | None:
        """The newest upload of the same artifact (organization, kind, name) a device of this type can run.

        A version for named device types fits only those types; one for none fits every device.
        """
        if artifact.hub_app is not None:
            # Each install of a hub app is rendered for its device; MeteorHub offers its updates.
            return None
        statement = select(Artifact).where(
            Artifact.organization_id == artifact.organization_id,
            Artifact.kind == artifact.kind,
            func.lower(Artifact.name) == artifact.name.lower(),
            Artifact.hub_app.is_(None),
        )
        statement = statement.where(_fits(device_type_id)).order_by(Artifact.created_at.desc(), Artifact.id.asc())
        return self.session.scalar(statement.limit(1))

    def others_share_content(self, artifact: Artifact) -> bool:
        """Whether another artifact (a version made with a changed spec) uses this one's stored object."""
        if artifact.storage_key is None:
            return False
        statement = select(Artifact.id).where(Artifact.storage_key == artifact.storage_key, Artifact.id != artifact.id)
        return self.session.scalars(statement.limit(1)).first() is not None

    def count_by_device_type(self, *, organization_id: uuid.UUID) -> dict[uuid.UUID, int]:
        """Count artifacts per device type they are for, omitting types with no artifacts."""
        statement = (
            select(artifact_device_types.c.device_type_id, func.count())
            .join(Artifact, Artifact.id == artifact_device_types.c.artifact_id)
            .where(Artifact.organization_id == organization_id)
            .group_by(artifact_device_types.c.device_type_id)
        )
        return {type_id: int(count) for type_id, count in self.session.execute(statement).all()}

    def create(self, artifact: Artifact) -> Artifact:
        """Add and flush metadata without committing or writing object storage.

        Database errors, including uniqueness violations, propagate.
        """
        self.session.add(artifact)
        self.session.flush()
        return artifact

    def delete(self, artifact: Artifact) -> None:
        """Delete and flush metadata without committing or deleting stored content.

        Database errors propagate.
        """
        self.session.delete(artifact)
        self.session.flush()
