"""FastAPI dependencies for the MeteorHub API."""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends

from app.artifacts.dependencies import get_object_storage
from app.core.config import Settings, get_settings
from app.deployments.dependencies import DeploymentSvc
from app.hub.service import HubService
from app.ports.storage import ObjectStorage


def get_hub_service(
    deployments: DeploymentSvc,
    storage: Annotated[ObjectStorage, Depends(get_object_storage)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> HubService:
    return HubService(deployments, storage, settings)


HubSvc = Annotated[HubService, Depends(get_hub_service)]
