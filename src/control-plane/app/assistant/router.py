"""Organization routes for the AI assistant."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, status

from app.assistant.dependencies import AssistantSettingsSvc, ChatSvc, Slots, enforce_rate_limit
from app.assistant.schemas import (
    AnswerResponse,
    AssistantStatus,
    ConversationDetail,
    ConversationSummary,
    ProviderFields,
    ProviderTestResult,
    QuestionRequest,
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
    organization_id: uuid.UUID,
    current_user: CurrentUser,
    service: AssistantSettingsSvc,
    slots: Slots,
    payload: ProviderFields,
):
    with slots.take(organization_id):
        return service.test(actor=current_user, organization_id=organization_id, payload=payload)


@router.get("/conversations", response_model=list[ConversationSummary])
def list_conversations(organization_id: uuid.UUID, current_user: CurrentUser, service: ChatSvc):
    """The signed-in user's own conversations, latest first. Nobody else can read them."""
    return service.list(actor=current_user, organization_id=organization_id)


@router.post(
    "/conversations",
    response_model=ConversationSummary,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(enforce_rate_limit)],
)
def create_conversation(organization_id: uuid.UUID, current_user: CurrentUser, service: ChatSvc):
    return service.create(actor=current_user, organization_id=organization_id)


@router.get("/conversations/{conversation_id}", response_model=ConversationDetail)
def get_conversation(
    organization_id: uuid.UUID, conversation_id: uuid.UUID, current_user: CurrentUser, service: ChatSvc
):
    return service.get(actor=current_user, organization_id=organization_id, conversation_id=conversation_id)


@router.delete("/conversations/{conversation_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_conversation(
    organization_id: uuid.UUID, conversation_id: uuid.UUID, current_user: CurrentUser, service: ChatSvc
) -> None:
    service.delete(actor=current_user, organization_id=organization_id, conversation_id=conversation_id)


@router.post(
    "/conversations/{conversation_id}/messages",
    response_model=AnswerResponse,
    dependencies=[Depends(enforce_rate_limit)],
)
def ask(
    organization_id: uuid.UUID,
    conversation_id: uuid.UUID,
    current_user: CurrentUser,
    service: ChatSvc,
    payload: QuestionRequest,
):
    """Ask a question and wait for the answer. A question that fails is not kept."""
    messages = service.ask(
        actor=current_user, organization_id=organization_id, conversation_id=conversation_id, question=payload
    )
    return AnswerResponse(messages=messages)
