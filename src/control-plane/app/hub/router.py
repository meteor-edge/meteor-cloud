"""MeteorHub: the catalog of ready-made apps, and installing them on devices."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.artifacts.dependencies import get_object_storage
from app.core.config import Settings, get_settings
from app.core.database import get_db
from app.hub.dependencies import HubSvc
from app.hub.publishing import HubListingRequest, HubListingResponse, HubPublishing
from app.hub.schemas import (
    HubAppDetail,
    HubAppSummary,
    HubInstalledApp,
    HubInstalledDetail,
    HubInstallRequest,
    HubInstallResponse,
    HubPreviewRequest,
    HubPreviewResponse,
    HubRollbackRequest,
    HubRollbackResponse,
    HubUninstallRequest,
    HubUninstallResponse,
)
from app.identity.dependencies import CurrentUser
from app.ports.storage import ObjectStorage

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
def rollback(
    organization_id: uuid.UUID,
    device_id: uuid.UUID,
    slug: str,
    current_user: CurrentUser,
    service: HubSvc,
    payload: HubRollbackRequest | None = None,
):
    """Install the earlier version that worked on the device again, with its settings and passwords."""
    return service.rollback(
        actor=current_user,
        organization_id=organization_id,
        device_id=device_id,
        slug=slug,
        deployment_id=payload.deployment_id if payload is not None else None,
    )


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


# --- Show in MeteorHub (platform admins, the whole installation) -----------------------------

platform_router = APIRouter(prefix="/api/v1/platform/hub/artifacts/{artifact_id}", tags=["hub"])


def get_publishing(
    session: Annotated[Session, Depends(get_db)],
    storage: Annotated[ObjectStorage, Depends(get_object_storage)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> HubPublishing:
    return HubPublishing(session, storage, settings)


Publishing = Annotated[HubPublishing, Depends(get_publishing)]


@platform_router.get("", response_model=HubListingResponse)
def hub_listing(
    artifact_id: uuid.UUID, current_user: CurrentUser, publishing: Publishing
) -> HubListingResponse:
    """Whether MeteorHub offers this artifact version, and what is missing before it can."""
    return publishing.show(current_user, artifact_id)


@platform_router.put("", response_model=HubListingResponse)
def show_in_hub(
    artifact_id: uuid.UUID, payload: HubListingRequest, current_user: CurrentUser, publishing: Publishing
) -> HubListingResponse:
    """Offer this version to every organization, in place of the one before it."""
    return publishing.publish(current_user, artifact_id, payload)


@platform_router.delete("", response_model=HubListingResponse)
def hide_from_hub(
    artifact_id: uuid.UUID, current_user: CurrentUser, publishing: Publishing
) -> HubListingResponse:
    """No new installs; devices that have the app keep it."""
    return publishing.unpublish(current_user, artifact_id)
