"""The apps a device group should have: list, add, remove, install where they are missing."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Response

from app.deployments.dependencies import DeploymentSvc
from app.deployments.group_app_service import GroupAppService
from app.deployments.software_schemas import (
    DeviceGroupApps,
    GroupApp,
    GroupAppAdd,
    GroupAppDevice,
    GroupAppInstall,
    GroupAppInstallResponse,
)
from app.identity.dependencies import CurrentUser

router = APIRouter(prefix="/api/v1/organizations/{organization_id}", tags=["fleet"])


def get_group_app_service(deployments: DeploymentSvc) -> GroupAppService:
    return GroupAppService(deployments.session, deployments)


GroupAppSvc = Annotated[GroupAppService, Depends(get_group_app_service)]


@router.get("/device-groups/{group_id}/apps", response_model=list[GroupApp])
def list_device_group_apps(
    organization_id: uuid.UUID, group_id: uuid.UUID, current_user: CurrentUser, service: GroupAppSvc
) -> list[GroupApp]:
    """The apps the group should have, and the others on its devices; one entry per app."""
    return service.list_for_group(actor=current_user, organization_id=organization_id, group_id=group_id)


@router.post("/device-groups/{group_id}/apps", response_model=list[GroupApp], status_code=201)
def add_device_group_app(
    organization_id: uuid.UUID,
    group_id: uuid.UUID,
    payload: GroupAppAdd,
    current_user: CurrentUser,
    service: GroupAppSvc,
) -> list[GroupApp]:
    """Put a Deploy's app on the group's list, in place of the version that was there."""
    return service.add(
        actor=current_user, organization_id=organization_id, group_id=group_id, deployment_id=payload.deployment_id
    )


@router.delete("/device-groups/{group_id}/apps/{workload_key}", status_code=204)
def remove_device_group_app(
    organization_id: uuid.UUID,
    group_id: uuid.UUID,
    workload_key: str,
    current_user: CurrentUser,
    service: GroupAppSvc,
) -> Response:
    """Take an app off the group's list. Nothing is uninstalled."""
    service.remove(
        actor=current_user, organization_id=organization_id, group_id=group_id, workload_key=workload_key
    )
    return Response(status_code=204)


@router.get("/device-groups/{group_id}/apps/{workload_key}/missing", response_model=list[GroupAppDevice])
def list_devices_without_app(
    organization_id: uuid.UUID,
    group_id: uuid.UUID,
    workload_key: str,
    current_user: CurrentUser,
    service: GroupAppSvc,
) -> list[GroupAppDevice]:
    return service.devices_without(
        actor=current_user, organization_id=organization_id, group_id=group_id, workload_key=workload_key
    )


@router.post(
    "/device-groups/{group_id}/apps/{workload_key}/install", response_model=GroupAppInstallResponse, status_code=201
)
def install_device_group_app(
    organization_id: uuid.UUID,
    group_id: uuid.UUID,
    workload_key: str,
    payload: GroupAppInstall,
    current_user: CurrentUser,
    service: GroupAppSvc,
) -> GroupAppInstallResponse:
    """Deploy the group's version and settings of the app to these devices of the group."""
    return service.install(
        actor=current_user,
        organization_id=organization_id,
        group_id=group_id,
        workload_key=workload_key,
        device_ids=payload.device_ids,
    )


@router.get("/devices/{device_id}/group-apps", response_model=DeviceGroupApps | None)
def list_group_apps_for_device(
    organization_id: uuid.UUID, device_id: uuid.UUID, current_user: CurrentUser, service: GroupAppSvc
) -> DeviceGroupApps | None:
    """The apps of the device's group, and whether this device has each one. Null without a group."""
    return service.list_for_device(actor=current_user, organization_id=organization_id, device_id=device_id)
