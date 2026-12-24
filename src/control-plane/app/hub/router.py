"""MeteorHub: the catalog of ready-made apps, and installing them on devices."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, File, UploadFile
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.exceptions import ValidationAppError
from app.hub.dependencies import HubSvc
from app.hub.published import MAX_ARCHIVE_BYTES
from app.hub.publishing import HubPublishing, PublishedAppResponse, PublishedAppUpdate
from app.hub.schemas import (
    HubAppDetail,
    HubAppSummary,
    HubInstalledApp,
    HubInstalledDetail,
    HubInstallRequest,
    HubInstallResponse,
    HubPreviewRequest,
    HubPreviewResponse,
    HubRollbackResponse,
    HubUninstallRequest,
    HubUninstallResponse,
)
from app.identity.dependencies import CurrentUser

router = APIRouter(prefix="/api/v1/organizations/{organization_id}/hub", tags=["hub"])


@router.get("/apps", response_model=list[HubAppSummary])
def list_apps(organization_id: uuid.UUID, current_user: CurrentUser, service: HubSvc):
    return service.list_apps(actor=current_user, organization_id=organization_id)


@router.get("/apps/{slug}", response_model=HubAppDetail)
def get_app(organization_id: uuid.UUID, slug: str, current_user: CurrentUser, service: HubSvc):
    return service.get_app(actor=current_user, organization_id=organization_id, slug=slug)


@router.post("/apps/{slug}/preview", response_model=HubPreviewResponse)
def preview(
    organization_id: uuid.UUID, slug: str, payload: HubPreviewRequest, current_user: CurrentUser, service: HubSvc
):
    """Which of these devices can run the app, and which build each one gets."""
    return service.preview(
        actor=current_user, organization_id=organization_id, slug=slug, device_ids=payload.device_ids
    )


@router.post("/apps/{slug}/install", response_model=HubInstallResponse, status_code=201)
def install(
    organization_id: uuid.UUID, slug: str, payload: HubInstallRequest, current_user: CurrentUser, service: HubSvc
):
    return service.install(
        actor=current_user,
        organization_id=organization_id,
        slug=slug,
        device_id=payload.device_id,
        values=payload.values,
        web=payload.web,
        web_hostname=payload.web_hostname,
        web_name=payload.web_name,
    )


@router.get("/installed", response_model=list[HubInstalledApp])
def list_installed(
    organization_id: uuid.UUID, current_user: CurrentUser, service: HubSvc, device_id: uuid.UUID | None = None
):
    return service.list_installed(actor=current_user, organization_id=organization_id, device_id=device_id)


@router.get("/devices/{device_id}/apps/{slug}", response_model=HubInstalledDetail)
def installed_app(
    organization_id: uuid.UUID, device_id: uuid.UUID, slug: str, current_user: CurrentUser, service: HubSvc
):
    """An installed app's settings, to change them (install again) or update it."""
    return service.installed_app(actor=current_user, organization_id=organization_id, device_id=device_id, slug=slug)


@router.post("/devices/{device_id}/apps/{slug}/update", response_model=HubInstallResponse, status_code=201)
def update(organization_id: uuid.UUID, device_id: uuid.UUID, slug: str, current_user: CurrentUser, service: HubSvc):
    """Install the catalog's current version with the app's settings and passwords."""
    return service.update(actor=current_user, organization_id=organization_id, device_id=device_id, slug=slug)


@router.post("/devices/{device_id}/apps/{slug}/rollback", response_model=HubRollbackResponse, status_code=201)
def rollback(organization_id: uuid.UUID, device_id: uuid.UUID, slug: str, current_user: CurrentUser, service: HubSvc):
    """Install the earlier version that worked on the device again, with its settings and passwords."""
    return service.rollback(actor=current_user, organization_id=organization_id, device_id=device_id, slug=slug)


@router.post("/devices/{device_id}/apps/{slug}/uninstall", response_model=HubUninstallResponse, status_code=202)
def uninstall(
    organization_id: uuid.UUID,
    device_id: uuid.UUID,
    slug: str,
    payload: HubUninstallRequest,
    current_user: CurrentUser,
    service: HubSvc,
):
    return service.uninstall(
        actor=current_user,
        organization_id=organization_id,
        device_id=device_id,
        slug=slug,
        delete_data=payload.delete_data,
    )


# --- apps published by platform admins (the whole installation) ------------------------------

platform_router = APIRouter(prefix="/api/v1/platform/hub/apps", tags=["hub"])


def get_publishing(session: Annotated[Session, Depends(get_db)]) -> HubPublishing:
    return HubPublishing(session)


Publishing = Annotated[HubPublishing, Depends(get_publishing)]


@platform_router.get("", response_model=list[PublishedAppResponse])
def list_published(current_user: CurrentUser, publishing: Publishing):
    return publishing.list_apps(current_user)


@platform_router.post("", response_model=PublishedAppResponse, status_code=201)
def publish(
    current_user: CurrentUser,
    publishing: Publishing,
    file: Annotated[UploadFile, File(description="The app folder as a .tar.gz (app.toml, README.md, ...)")],
):
    """Publish an app, or a new version of one, for every organization of this installation."""
    data = file.file.read(MAX_ARCHIVE_BYTES + 1)
    if len(data) > MAX_ARCHIVE_BYTES:
        raise ValidationAppError("hub_app_invalid", f"The archive is over {MAX_ARCHIVE_BYTES // (1024 * 1024)} MB.")
    return publishing.publish(current_user, data)


@platform_router.patch("/{slug}", response_model=PublishedAppResponse)
def update_published(slug: str, payload: PublishedAppUpdate, current_user: CurrentUser, publishing: Publishing):
    """Unlist (no new installs; devices that run it keep it) or list again."""
    return publishing.update(current_user, slug, payload)


@platform_router.delete("/{slug}", status_code=204)
def remove_published(slug: str, current_user: CurrentUser, publishing: Publishing):
    publishing.remove(current_user, slug)
