"""Organization routes for the AI assistant."""

from __future__ import annotations

import uuid
from functools import partial

from fastapi import APIRouter, Depends, status

from app.assistant.dependencies import ActionsSvc, AssistantSettingsSvc, ChatSvc, Slots, enforce_rate_limit
from app.assistant.schemas import (
    ActionView,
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
from app.assistant.stream import AnswerStream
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
    stream: bool = False,
):
    """Ask a question and wait for the answer. A question that fails is not kept.

    With ``stream=1`` the answer arrives as server-sent events while it is written: ``text`` (a
    piece of text), ``tool`` (it looks something up; text so far was not the answer), then
    ``done`` with the same body as without streaming, or ``error``.
    """
    ask = partial(
        service.ask,
        actor=current_user,
        organization_id=organization_id,
        conversation_id=conversation_id,
        question=payload,
    )
    if stream:
        return AnswerStream(lambda on_event: AnswerResponse(messages=ask(on_event=on_event)))
    return AnswerResponse(messages=ask())


@router.post("/actions/{action_id}/confirm", response_model=ActionView)
def confirm_action(organization_id: uuid.UUID, action_id: uuid.UUID, current_user: CurrentUser, service: ActionsSvc):
    """Run a proposed change, as the signed-in user. Check ``status``: a refused change is ``failed``."""
    return service.confirm(actor=current_user, organization_id=organization_id, action_id=action_id)


@router.post("/actions/{action_id}/cancel", response_model=ActionView)
def cancel_action(organization_id: uuid.UUID, action_id: uuid.UUID, current_user: CurrentUser, service: ActionsSvc):
    return service.cancel(actor=current_user, organization_id=organization_id, action_id=action_id)
