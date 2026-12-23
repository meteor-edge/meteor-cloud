"""Platform admins publish, unlist and remove MeteorHub apps of their own (app/hub/published.py)."""

from __future__ import annotations

import hashlib
import tempfile
from datetime import datetime
from pathlib import Path

from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.artifacts.models import Artifact
from app.audit.service import AuditRecorder
from app.authorization.platform import is_platform_admin
from app.core.exceptions import ConflictError, ForbiddenError, NotFoundError, ValidationAppError
from app.deployments.models import Deployment
from app.deployments.software_models import DeviceSoftware, SoftwareSyncStatus
from app.hub.catalog import CatalogError, catalog
from app.hub.models import HubPublishedApp
from app.hub.published import HubCatalog, check_upload, manifest_of
from app.identity.models import User


class PublishedAppResponse(BaseModel):
    slug: str
    title: str
    version: str
    listed: bool
    size_bytes: int
    checksum_sha256: str
    # Devices of every organization that should run the app now.
    installed_on: int
    updated_at: datetime


class PublishedAppUpdate(BaseModel):
    listed: bool


class HubPublishing:
    def __init__(self, session: Session) -> None:
        self.session = session
        self.audit = AuditRecorder(session)

    def _require(self, actor: User) -> None:
        if not is_platform_admin(self.session, actor.id):
            raise ForbiddenError("platform_admin_required", "Only platform admins publish MeteorHub apps.")

    def list_apps(self, actor: User) -> list[PublishedAppResponse]:
        self._require(actor)
        rows = self.session.scalars(select(HubPublishedApp).order_by(HubPublishedApp.slug)).all()
        return [self._response(row) for row in rows]

    def publish(self, actor: User, data: bytes) -> PublishedAppResponse:
        """Add an app, or a new version of one: checked like the shipped catalog."""
        self._require(actor)
        others = {slug: entry.app for slug, entry in HubCatalog(self.session).entries.items() if entry.published}
        with tempfile.TemporaryDirectory() as scratch:
            try:
                manifest = manifest_of(data)
                slug = manifest["slug"]
                previous = others.get(slug)
                if previous is not None and previous.version == manifest.get("version"):
                    raise ConflictError(
                        "hub_app_version_exists",
                        f"{slug} {previous.version} is published already. Raise the version.",
                    )
                app = check_upload(data, others, Path(scratch), previous)
            except CatalogError as exc:
                raise ValidationAppError("hub_app_invalid", str(exc)) from exc
        row = self.session.scalar(select(HubPublishedApp).where(HubPublishedApp.slug == app.slug).with_for_update())
        if row is not None and row.version == app.version:
            raise ConflictError(
                "hub_app_version_exists", f"{app.slug} {app.version} is published already. Raise the version."
            )
        previous = row.version if row is not None else None
        if row is None:
            row = HubPublishedApp(slug=app.slug, listed=True)
            self.session.add(row)
        row.version, row.title = app.version, app.title
        row.archive, row.size_bytes = data, len(data)
        row.checksum_sha256 = hashlib.sha256(data).hexdigest()
        row.published_by_user_id = actor.id
        self.session.flush()
        self.audit.record(
            actor=actor,
            action="hub_app.publish",
            resource_type="hub_app",
            resource_id=row.id,
            metadata={"slug": app.slug, "version": app.version, "previous_version": previous},
        )
        self.session.commit()
        return self._response(row)

    def update(self, actor: User, slug: str, payload: PublishedAppUpdate) -> PublishedAppResponse:
        self._require(actor)
        row = self._row(slug)
        if row.listed != payload.listed:
            row.listed = payload.listed
            self.audit.record(
                actor=actor,
                action="hub_app.list" if payload.listed else "hub_app.unlist",
                resource_type="hub_app",
                resource_id=row.id,
                metadata={"slug": slug, "version": row.version},
            )
            self.session.commit()
        return self._response(row)

    def remove(self, actor: User, slug: str) -> None:
        """Only when no device of any organization should run it; unlist it first otherwise."""
        self._require(actor)
        row = self._row(slug)
        installed = self._installed_on(slug)
        if installed:
            raise ConflictError(
                "hub_app_in_use",
                f"{slug} is installed on {installed} device(s). Unlist it so no one installs it again, "
                "and remove it once they uninstalled it.",
            )
        self.audit.record(
            actor=actor,
            action="hub_app.remove",
            resource_type="hub_app",
            resource_id=row.id,
            metadata={"slug": slug, "version": row.version},
        )
        self.session.delete(row)
        self.session.commit()

    def _row(self, slug: str) -> HubPublishedApp:
        row = self.session.scalar(select(HubPublishedApp).where(HubPublishedApp.slug == slug))
        if row is None:
            hint = " It ships with MeteorCloud; change it in the repository." if slug in catalog() else ""
            raise NotFoundError("hub_app_not_found", f"No published MeteorHub app {slug}.{hint}")
        return row

    def _installed_on(self, slug: str) -> int:
        return int(
            self.session.scalar(
                select(func.count(func.distinct(DeviceSoftware.device_id)))
                .join(Deployment, Deployment.id == DeviceSoftware.desired_deployment_id)
                .join(Artifact, Artifact.id == Deployment.artifact_id)
                .where(Artifact.hub_app == slug, DeviceSoftware.sync_status != SoftwareSyncStatus.CANCELLED.value)
            )
            or 0
        )

    def _response(self, row: HubPublishedApp) -> PublishedAppResponse:
        return PublishedAppResponse(
            slug=row.slug,
            title=row.title,
            version=row.version,
            listed=row.listed,
            size_bytes=row.size_bytes,
            checksum_sha256=row.checksum_sha256,
            installed_on=self._installed_on(row.slug),
            updated_at=row.updated_at,
        )
