"""Organization-scoped Deploy HTTP routes."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel, Field

from app.core.config import Settings, get_settings
from app.deployments.apps import AppRedeployRequest, AppResponse, AppRunRequest, AppRunResponse, AppService
from app.deployments.dependencies import DeploymentSvc
from app.deployments.schemas import (
    DeploymentCreate,
    DeploymentPreview,
    DeploymentResponse,
    RollbackPreview,
    RollbackResponse,
    UninstallPreview,
    UninstallRequest,
    UninstallResponse,
)
from app.deployments.secrets import DeploymentSecrets
from app.devices.dependencies import CurrentDevice
from app.devices.schemas import Page
from app.identity.dependencies import CurrentUser

router = APIRouter(
    prefix="/api/v1/organizations/{organization_id}/deployments",
    tags=["deployments"],
)

apps_router = APIRouter(prefix="/api/v1/organizations/{organization_id}/devices/{device_id}/apps", tags=["apps"])

agent_secrets_router = APIRouter(prefix="/api/v1/agent", tags=["agent"])


class AgentSecretsRequest(BaseModel):
    workload_key: str = Field(min_length=1, max_length=255)
    deployment_id: uuid.UUID


class AgentSecretsResponse(BaseModel):
    # Secret values.
    env: dict[str, str]


@apps_router.post("/run", response_model=AppRunResponse, status_code=201)
def run_app(
    organization_id: uuid.UUID,
    device_id: uuid.UUID,
    current_user: CurrentUser,
    service: DeploymentSvc,
    payload: AppRunRequest,
) -> AppRunResponse:
    """Make an artifact version from an image and deploy it to this device, with a public URL if asked."""
    return AppService(service).run(
        actor=current_user, organization_id=organization_id, device_id=device_id, payload=payload
    )


@apps_router.get("/deployed", response_model=list[AppResponse])
def list_apps(
    organization_id: uuid.UUID, device_id: uuid.UUID, current_user: CurrentUser, service: DeploymentSvc
) -> list[AppResponse]:
    """Single-container apps of the device, and whether a newer image is in the registry."""
    return AppService(service).list_apps(actor=current_user, organization_id=organization_id, device_id=device_id)


@apps_router.post("/{workload_key}/redeploy", response_model=AppRunResponse, status_code=201)
def redeploy_app(
    organization_id: uuid.UUID,
    device_id: uuid.UUID,
    workload_key: str,
    current_user: CurrentUser,
    service: DeploymentSvc,
    payload: AppRedeployRequest,
) -> AppRunResponse:
    return AppService(service).redeploy(
        actor=current_user,
        organization_id=organization_id,
        device_id=device_id,
        workload_key=workload_key,
        payload=payload,
    )


@agent_secrets_router.post("/software/secrets", response_model=AgentSecretsResponse)
def agent_deployment_secrets(
    payload: AgentSecretsRequest,
    device: CurrentDevice,
    response: Response,
    service: DeploymentSvc,
    settings: Annotated[Settings, Depends(get_settings)],
) -> AgentSecretsResponse:
    """Values of a Deploy's secret_env, for the agent that is about to start it."""
    response.headers["Cache-Control"] = "no-store"
    return AgentSecretsResponse(
        env=DeploymentSecrets(service.session, settings).for_device(
            device=device, workload_key=payload.workload_key, deployment_id=payload.deployment_id
        )
    )


@router.get("", response_model=Page[DeploymentResponse])
def list_deployments(
    organization_id: uuid.UUID,
    current_user: CurrentUser,
    service: DeploymentSvc,
    status: Annotated[str | None, Query(max_length=32)] = None,
    artifact_id: Annotated[uuid.UUID | None, Query()] = None,
    artifact_name: Annotated[str | None, Query(max_length=120)] = None,
    device_id: Annotated[uuid.UUID | None, Query()] = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> Page[DeploymentResponse]:
    return service.list_deployments(
        actor=current_user,
        organization_id=organization_id,
        status=status,
        artifact_id=artifact_id,
        artifact_name=artifact_name,
        device_id=device_id,
        page=page,
        page_size=page_size,
    )


@router.post("", response_model=DeploymentResponse, status_code=201)
def create_deployment(
    organization_id: uuid.UUID,
    current_user: CurrentUser,
    service: DeploymentSvc,
    payload: DeploymentCreate,
) -> DeploymentResponse:
    return service.create_deployment(
        actor=current_user,
        organization_id=organization_id,
        payload=payload,
    )


@router.post("/preview", response_model=DeploymentPreview)
def preview_deployment(
    organization_id: uuid.UUID,
    current_user: CurrentUser,
    service: DeploymentSvc,
    payload: DeploymentCreate,
) -> DeploymentPreview:
    """Dry run of create: the settings and what each device would do. Nothing is written."""
    return service.preview_deployment(actor=current_user, organization_id=organization_id, payload=payload)


@router.get("/{deployment_id}", response_model=DeploymentResponse)
def get_deployment(
    organization_id: uuid.UUID,
    deployment_id: uuid.UUID,
    current_user: CurrentUser,
    service: DeploymentSvc,
) -> DeploymentResponse:
    return service.get_deployment(
        actor=current_user,
        organization_id=organization_id,
        deployment_id=deployment_id,
    )


@router.post("/{deployment_id}/cancel", response_model=DeploymentResponse)
def cancel_deployment(
    organization_id: uuid.UUID,
    deployment_id: uuid.UUID,
    current_user: CurrentUser,
    service: DeploymentSvc,
) -> DeploymentResponse:
    return service.cancel_deployment(
        actor=current_user,
        organization_id=organization_id,
        deployment_id=deployment_id,
    )


@router.post("/{deployment_id}/pause", response_model=DeploymentResponse)
def pause_deployment(
    organization_id: uuid.UUID,
    deployment_id: uuid.UUID,
    current_user: CurrentUser,
    service: DeploymentSvc,
) -> DeploymentResponse:
    return service.pause_deployment(
        actor=current_user,
        organization_id=organization_id,
        deployment_id=deployment_id,
    )


@router.post("/{deployment_id}/resume", response_model=DeploymentResponse)
def resume_deployment(
    organization_id: uuid.UUID,
    deployment_id: uuid.UUID,
    current_user: CurrentUser,
    service: DeploymentSvc,
) -> DeploymentResponse:
    return service.resume_deployment(
        actor=current_user,
        organization_id=organization_id,
        deployment_id=deployment_id,
    )


@router.post("/{deployment_id}/retry-failed", response_model=DeploymentResponse)
def retry_failed_deployment(
    organization_id: uuid.UUID,
    deployment_id: uuid.UUID,
    current_user: CurrentUser,
    service: DeploymentSvc,
) -> DeploymentResponse:
    return service.retry_failed(
        actor=current_user,
        organization_id=organization_id,
        deployment_id=deployment_id,
    )


@router.post("/{deployment_id}/rollback", response_model=RollbackResponse, status_code=201)
def rollback_deployment(
    organization_id: uuid.UUID,
    deployment_id: uuid.UUID,
    current_user: CurrentUser,
    service: DeploymentSvc,
    device_id: uuid.UUID | None = None,
) -> RollbackResponse:
    """``device_id``: this device only; the others keep this deployment."""
    return service.rollback_deployment(
        actor=current_user,
        organization_id=organization_id,
        deployment_id=deployment_id,
        device_id=device_id,
    )


@router.post("/{deployment_id}/uninstall", response_model=UninstallResponse, status_code=202)
def uninstall_deployment(
    organization_id: uuid.UUID,
    deployment_id: uuid.UUID,
    payload: UninstallRequest,
    current_user: CurrentUser,
    service: DeploymentSvc,
    device_id: uuid.UUID | None = None,
) -> UninstallResponse:
    """Remove this deployment's software from the devices where it is current (owners and admins).

    ``device_id``: from this device only; the others keep it.
    """
    return service.uninstall_deployment(
        actor=current_user,
        organization_id=organization_id,
        deployment_id=deployment_id,
        delete_data=payload.delete_data,
        device_ids=payload.device_ids,
        device_id=device_id,
    )


@router.get("/{deployment_id}/uninstall-preview", response_model=UninstallPreview)
def preview_uninstall(
    organization_id: uuid.UUID,
    deployment_id: uuid.UUID,
    current_user: CurrentUser,
    service: DeploymentSvc,
    device_id: uuid.UUID | None = None,
) -> UninstallPreview:
    """Which devices an uninstall would act on; nothing is written."""
    return service.preview_uninstall(
        actor=current_user, organization_id=organization_id, deployment_id=deployment_id, device_id=device_id
    )


@router.get("/{deployment_id}/rollback-preview", response_model=RollbackPreview)
def preview_rollback(
    organization_id: uuid.UUID,
    deployment_id: uuid.UUID,
    current_user: CurrentUser,
    service: DeploymentSvc,
    device_id: uuid.UUID | None = None,
) -> RollbackPreview:
    """Where a rollback would send each device; nothing is written."""
    return service.preview_rollback(
        actor=current_user, organization_id=organization_id, deployment_id=deployment_id, device_id=device_id
    )
