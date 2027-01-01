"""The organization whose artifacts MeteorHub offers, and the apps MeteorCloud puts into it.

It is called meteor-edge and is made once the installation has a platform admin, who owns it. The
apps of ``catalog/`` are added there as artifacts, already shown in the hub. A MeteorCloud upgrade
adds their newer versions the same way; a version somebody made there stays in use until the
shipped one is the same or newer.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import logging
import uuid
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.artifacts.kinds import ArtifactKind, ArtifactSource, validate_artifact_spec
from app.artifacts.models import HUB_SHIPPED, HUB_SLUG, Artifact
from app.artifacts.service import build_storage_key
from app.artifacts.stack_bundles import BUNDLE_CONTENT_TYPE, BUNDLE_FILE_NAME, build_bundle
from app.artifacts.stacks import COMPOSE_CONTENT_TYPE, COMPOSE_FILE_NAME, render_compose
from app.audit.service import AuditRecorder
from app.authorization.models import MembershipStatus
from app.core.config import Settings, get_settings
from app.core.exceptions import AppError, ConflictError
from app.devices.catalog import install_catalog
from app.devices.models import DeviceType
from app.hub.catalog import CatalogError, HubApp, app_folder, catalog
from app.hub.from_artifact import Parts, artifact_parts
from app.hub.models import HubPublishedApp
from app.hub.published import stored_app, version_key
from app.identity.models import User
from app.ports.storage import ObjectStorage
from app.tenancy.models import Organization, OrganizationMembership, OrganizationRole
from app.tenancy.repository import MembershipRepository, OrganizationRepository

logger = logging.getLogger(__name__)

HOME_NAME = "meteor-edge"
_RETRY_SECONDS = 60


def lock_hub(session: Session) -> None:
    """One change of what the hub offers at a time, until the next commit. Taken before any other lock."""
    session.execute(select(func.pg_advisory_xact_lock(func.hashtextextended("hub-publish", 0))))


def hub_home(session: Session) -> Organization | None:
    return session.scalar(select(Organization).where(Organization.is_hub_home))


def shown_in_hub(session: Session, artifact_ids: Iterable[uuid.UUID]) -> set[uuid.UUID]:
    """The artifact versions that MeteorHub offers now."""
    return set(
        session.scalars(
            select(HubPublishedApp.artifact_id).where(
                HubPublishedApp.artifact_id.in_(list(artifact_ids)), HubPublishedApp.listed
            )
        )
    )


def kept_for_hub(session: Session, artifacts: Iterable[Artifact]) -> set[uuid.UUID]:
    """The versions that cannot be deleted: offered now, or the way back to what MeteorCloud ships."""
    artifacts = list(artifacts)
    return shown_in_hub(session, [artifact.id for artifact in artifacts]) | {
        artifact.id for artifact in artifacts if is_built_in(artifact, (artifact.metadata_ or {}).get(HUB_SLUG))
    }


def is_built_in(artifact: Artifact, slug: str | None) -> bool:
    """The artifact is this app as this MeteorCloud ships it."""
    shipped = catalog().get(slug or "")
    return shipped is not None and (artifact.metadata_ or {}).get(HUB_SHIPPED) == shipped.version


def ensure_home(session: Session) -> Organization | None:
    """The hub's organization, made when there is none; None while nobody is a platform admin.

    One that is already called meteor-edge is used only when a platform admin owns it: a customer's
    organization is never taken over.
    """
    home = hub_home(session)
    if home is not None:
        return home
    admins = select(User).where(User.is_superuser, User.is_active).order_by(User.created_at, User.id)
    admin = session.scalar(admins.limit(1))
    if admin is None:
        return None
    organizations = OrganizationRepository(session)
    organizations.lock_slugs()
    home = organizations.get_by_slug(HOME_NAME)
    if home is not None and _owned_by_platform_admin(session, home):
        home.is_hub_home = True
        action = "organization.hub_home"
    else:
        slug, number = HOME_NAME, 1
        while organizations.get_by_slug(slug) or organizations.get_previous_slug(slug):
            number += 1
            slug = f"{HOME_NAME}-{number}"
        home = organizations.create(
            name=HOME_NAME,
            slug=slug,
            description="The apps of MeteorHub.",
            created_by_user_id=admin.id,
        )
        home.is_hub_home = True
        MembershipRepository(session).create(
            organization_id=home.id, user_id=admin.id, role=OrganizationRole.OWNER
        )
        action = "organization.create"
    AuditRecorder(session).record(
        organization_id=home.id,
        action=action,
        resource_type="organization",
        resource_id=home.id,
        actor_type="system",
        actor_id="meteorhub",
        metadata={"name": home.name, "slug": home.slug},
    )
    session.flush()
    return home


def _owned_by_platform_admin(session: Session, organization: Organization) -> bool:
    memberships = session.scalars(
        select(OrganizationMembership)
        .join(User, User.id == OrganizationMembership.user_id)
        .where(
            OrganizationMembership.organization_id == organization.id,
            OrganizationMembership.status == MembershipStatus.ACTIVE.value,
            User.is_superuser,
            User.is_active,
        )
    )
    return any(membership.role_key == OrganizationRole.OWNER.value for membership in memberships)


def artifact_spec(settings: Settings, parts: Parts) -> dict[str, Any]:
    host = f"{settings.registry_public_host}/"
    own = {
        f"{service['image']}@{service['image_digest']}"
        for service in parts.spec["services"]
        if settings.registry_public_host and service["image"].startswith(host) and service.get("image_digest")
    }
    spec = validate_artifact_spec(ArtifactKind.DOCKER_COMPOSE, {**parts.spec, "registry_images": sorted(own)})
    assert spec is not None
    return spec


def save_artifact(
    session: Session,
    storage: ObjectStorage,
    settings: Settings,
    *,
    organization_id: uuid.UUID,
    app: HubApp,
    folder: Path,
    version: str,
    name: str | None = None,
    shipped: bool = False,
    created_by: uuid.UUID | None = None,
) -> Artifact:
    """The app as an artifact of the hub's organization. Flushes; the caller commits."""
    device_types = _device_types(session, organization_id, app.device_types)
    parts = artifact_parts(app, folder)
    spec = artifact_spec(settings, parts)
    compose = render_compose(spec)
    if parts.files:
        data, file_name, content_type = build_bundle(compose, parts.files), BUNDLE_FILE_NAME, BUNDLE_CONTENT_TYPE
    else:
        data, file_name, content_type = compose.encode(), COMPOSE_FILE_NAME, COMPOSE_CONTENT_TYPE
    artifact_id = uuid.uuid4()
    key = build_storage_key(organization_id, artifact_id, file_name)
    storage.put(key, io.BytesIO(data), content_type=content_type)
    artifact = Artifact(
        id=artifact_id,
        organization_id=organization_id,
        device_types=device_types,
        name=name or app.title,
        version=version,
        kind=ArtifactKind.DOCKER_COMPOSE,
        source=ArtifactSource.FILE,
        spec=spec,
        description="Comes with MeteorCloud." if shipped else None,
        file_name=file_name,
        content_type=content_type,
        storage_key=key,
        size_bytes=len(data),
        checksum_sha256=hashlib.sha256(data).hexdigest(),
        platforms=[],
        metadata_={
            "stack": True,
            **({"bundle": True} if parts.files else {}),
            HUB_SLUG: app.slug,
            **({HUB_SHIPPED: app.version} if shipped else {}),
        },
        app_page=parts.page.stored(),
        created_by_user_id=created_by,
    )
    session.add(artifact)
    session.flush()
    return artifact


def _device_types(session: Session, organization_id: uuid.UUID, keys: list[str]) -> list[DeviceType]:
    """The organization's own rows of these built-in device types."""
    if not keys:
        return []
    install_catalog(session, organization_id)  # also those a newer MeteorCloud added since
    rows = session.scalars(select(DeviceType).where(DeviceType.organization_id == organization_id))
    found = [row for row in rows if (row.metadata_ or {}).get("builtin") in keys]
    if len(found) < len(set(keys)):
        # Without it, the app would be for every device.
        raise ConflictError(
            "hub_device_type_missing",
            f"{HOME_NAME} no longer has all of these built-in device types: {', '.join(keys)}.",
        )
    return found


def sync_shipped_apps(session: Session, storage: ObjectStorage, settings: Settings) -> bool:
    """Add what is new in this version of MeteorCloud. False while there is no platform admin yet."""
    lock_hub(session)
    home = ensure_home(session)
    session.commit()
    if home is None:
        return False
    # First: a shipped version may take the place of one of them.
    _add_older_apps(session, storage, settings, home.id)
    for slug, app in catalog().items():
        lock_hub(session)
        row = session.scalar(select(HubPublishedApp).where(HubPublishedApp.slug == slug))
        # Not twice, and not an older one.
        if row is not None and row.shipped_version and version_key(row.shipped_version) >= version_key(app.version):
            session.commit()
            continue
        try:
            artifact = _add(session, storage, settings, home.id, app, app_folder(slug), shipped=True)
        except ConflictError as exc:  # stops no other app; tried again at the next start
            logger.warning("MeteorHub app %s is not added as an artifact: %s", slug, exc.message)
            session.commit()
            continue
        if row is None:
            row = HubPublishedApp(slug=slug, title=app.title, version=app.version, listed=True)
            session.add(row)
        if row.checksum_sha256 is None or version_key(app.version) >= version_key(row.version):
            # An unticked app stays unticked.
            row.title, row.version, row.artifact_id = app.title, app.version, artifact.id
            row.source_artifact_id = None
            if not row.from_upload:  # else its files are nowhere else yet
                row.archive = row.checksum_sha256 = None
        row.shipped_version = app.version
        session.commit()
    return True


def _add_older_apps(session: Session, storage: ObjectStorage, settings: Settings, home_id: uuid.UUID) -> None:
    """Artifacts of the apps that were published before they came from artifacts, unlisted ones too."""
    for slug in session.scalars(select(HubPublishedApp.slug).where(HubPublishedApp.from_upload)).all():
        lock_hub(session)
        row = session.scalar(
            select(HubPublishedApp).where(HubPublishedApp.slug == slug).execution_options(populate_existing=True)
        )
        if row is not None and row.from_upload:
            try:
                if row.archive is not None:
                    # Its own files: the hub may offer the version that comes with MeteorCloud by now.
                    made = _add(session, storage, settings, home_id, *stored_app(row))
                    if row.artifact_id is None:
                        row.artifact_id = made.id
                    else:
                        row.archive = row.checksum_sha256 = None  # a shipped version took over
                row.from_upload = False  # once: somebody may delete the artifact
            except AppError as exc:
                logger.warning("MeteorHub app %s is not added as an artifact: %s", slug, exc.message)
            except CatalogError as exc:
                logger.warning("MeteorHub app %s is not added as an artifact: %s", slug, exc)
            except ValidationError:
                logger.warning("MeteorHub app %s has a README or settings too large for an artifact; skipped", slug)
        session.commit()


def _add(
    session: Session,
    storage: ObjectStorage,
    settings: Settings,
    home_id: uuid.UUID,
    app: HubApp,
    folder: Path,
    *,
    shipped: bool = False,
) -> Artifact:
    # An organization that was there before may have its own app of this name: that one stays its own.
    names = select(Artifact.metadata_).where(
        Artifact.organization_id == home_id,
        Artifact.kind == ArtifactKind.DOCKER_COMPOSE,
        func.lower(Artifact.name) == app.title.lower(),
        Artifact.hub_app.is_(None),
    )
    clash = any((metadata or {}).get(HUB_SLUG) != app.slug for metadata in session.scalars(names))
    name = f"{app.title} (MeteorHub)" if clash else app.title
    taken = {
        version.lower()
        for version in session.scalars(
            select(Artifact.version).where(
                Artifact.organization_id == home_id,
                func.lower(Artifact.name) == name.lower(),
                Artifact.hub_app.is_(None),
            )
        )
    }
    # Somebody made a version of this number themselves.
    version = f"{app.version}+meteorcloud" if app.version.lower() in taken else app.version
    return save_artifact(
        session,
        storage,
        settings,
        organization_id=home_id,
        app=app,
        folder=folder,
        version=version,
        name=name,
        shipped=shipped,
    )


def _sync_with_new_session() -> bool:
    from app.artifacts.dependencies import get_object_storage
    from app.core.database import SessionLocal

    with SessionLocal() as session:
        return sync_shipped_apps(session, get_object_storage(), get_settings())


async def run_shipped_apps_sync() -> None:
    """Until it worked once: the storage may start later, and so may the first platform admin."""
    while True:
        try:
            if await asyncio.to_thread(_sync_with_new_session):
                return
        except Exception:
            logger.exception("Could not add the MeteorHub apps as artifacts; trying again in %d s", _RETRY_SECONDS)
        await asyncio.sleep(_RETRY_SECONDS)
