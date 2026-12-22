"""Organization routes for the AI assistant."""

from __future__ import annotations

import uuid

from fastapi import APIRouter

from app.assistant.dependencies import AssistantSettingsSvc
from app.assistant.schemas import (
    AssistantStatus,
    ProviderFields,
    ProviderTestResult,
    SettingsResponse,
    SettingsUpdate,
)
from app.identity.dependencies import CurrentUser

router = APIRouter(prefix="/api/v1/organizations/{organization_id}/assistant", tags=["assistant"])


@router.get("/status", response_model=AssistantStatus)
def get_status(organization_id: uuid.UUID, current_user: CurrentUser, service: AssistantSettingsSvc):
    return service.status(actor=current_user, organization_id=organization_id)


@router.get("/settings", response_model=SettingsResponse)
def get_assistant_settings(organization_id: uuid.UUID, current_user: CurrentUser, service: AssistantSettingsSvc):
    return service.get(actor=current_user, organization_id=organization_id)


@router.put("/settings", response_model=SettingsResponse)
def update_assistant_settings(
    organization_id: uuid.UUID, current_user: CurrentUser, service: AssistantSettingsSvc, payload: SettingsUpdate
):
    return service.update(actor=current_user, organization_id=organization_id, payload=payload)


@router.post("/settings/test", response_model=ProviderTestResult)
def test_assistant_settings(
    organization_id: uuid.UUID, current_user: CurrentUser, service: AssistantSettingsSvc, payload: ProviderFields
):
    return service.test(actor=current_user, organization_id=organization_id, payload=payload)
