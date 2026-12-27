"""Artifact versions for images pushed to the organization's registry (issue #165).

A push of ``acme/web:1.4`` makes artifact ``web`` version ``1.4``: kind ``docker``, source
``registry_image``, pinned by manifest digest. The digest is the identity and the tag the version,
so pushing ``1.4`` again with other content makes a new row and marks the old one
``tag_moved_at``. The old row stays deployable and a rollback target: the registry keeps its
image while an artifact uses it.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.artifacts.app_page import fit_page, previous_page
from app.artifacts.kinds import ArtifactKind, ArtifactSource
from app.artifacts.models import Artifact
from app.artifacts.schemas import valid_version

_MAX_NAME = 120


def sync_registry_artifact(
    session: Session,
    *,
    organization_id: uuid.UUID,
    repository: str,
    tag: str,
    image_ref: str,
    digest: str,
    size_bytes: int,
    platforms: list[dict[str, Any]],
    created_by_user_id: uuid.UUID | None = None,
    pushed_by_token_id: uuid.UUID | None = None,
) -> Artifact | None:
    """The artifact for this tag and digest, made if missing; None when the tag is no valid version.

    Other digests of the same tag are marked moved; a tag moved back to an older digest makes
    that row current again. Only flushes: the caller holds the tag's lock and commits.
    """
    if len(repository) > _MAX_NAME or not valid_version(tag):
        return None
    rows = session.scalars(
        select(Artifact).where(
            Artifact.organization_id == organization_id,
            Artifact.source == ArtifactSource.REGISTRY_IMAGE,
            func.lower(Artifact.name) == repository.lower(),
            func.lower(Artifact.version) == tag.lower(),
        )
    ).all()
    # Versions a user made from a registry version (create_version) are not this tag's rows.
    rows = [row for row in rows if "copied_from" not in (row.metadata_ or {})]
    now = datetime.now(UTC)
    current = None
    for row in rows:
        if row.image_digest == digest:
            current = row
            row.tag_moved_at = None
        elif row.tag_moved_at is None:
            row.tag_moved_at = now
    if current is None:
        # The README and settings of the version before it; a push has no install defaults.
        page = previous_page(session, organization_id, ArtifactKind.DOCKER, repository)
        current = Artifact(
            organization_id=organization_id,
            name=repository,
            version=tag,
            kind=ArtifactKind.DOCKER,
            source=ArtifactSource.REGISTRY_IMAGE,
            image_ref=image_ref,
            image_digest=digest,
            size_bytes=size_bytes,
            platforms=platforms,
            app_page=fit_page(page, ArtifactKind.DOCKER, None)[0].stored(),
            metadata_={"pushed_by_token_id": str(pushed_by_token_id)} if pushed_by_token_id else {},
            created_by_user_id=created_by_user_id,
        )
        session.add(current)
    session.flush()
    return current


def registry_artifact_digests(session: Session, organization_id: uuid.UUID, image_prefix: str) -> set[str]:
    """Digests of the organization's registry artifacts whose image starts with ``host/namespace/repo:``."""
    return set(
        session.scalars(
            select(Artifact.image_digest).where(
                Artifact.organization_id == organization_id,
                Artifact.source == ArtifactSource.REGISTRY_IMAGE,
                Artifact.image_ref.startswith(image_prefix, autoescape=True),
                Artifact.image_digest.is_not(None),
            )
        )
    )
