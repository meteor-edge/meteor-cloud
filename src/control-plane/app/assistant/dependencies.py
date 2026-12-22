"""FastAPI dependencies for the assistant API."""

from __future__ import annotations

from functools import lru_cache
from typing import Annotated

from fastapi import Depends
from sqlalchemy.orm import Session

from app.adapters import chat_model, rate_limiter
from app.applications.dependencies import get_data_plane_api
from app.artifacts.dependencies import ArtifactSvc
from app.assistant.actions import ActionService
from app.assistant.chat import ChatService
from app.assistant.docs_index import get_docs_index
from app.assistant.limits import ANSWER_SLOTS, AnswerSlots
from app.assistant.settings import AssistantSettingsService, ChatModelFactory
from app.assistant.tools.base import ToolServices
from app.audit.service import AuditRecorder
from app.authorization.service import AuthzService
from app.core.config import Settings, get_settings
from app.core.database import get_db
from app.core.exceptions import AppError
from app.core.metrics import RATE_LIMITED
from app.deployments.dependencies import DeploymentSvc
from app.deployments.software_dependencies import DeviceSoftwareSvc
from app.device_actions.router import ActionSvc
from app.devices.dependencies import FleetSvc
from app.devices.rate_limit import retry_after_seconds
from app.identity.dependencies import CurrentUser
from app.ports.cache import RateLimiter
from app.ports.data_plane import DataPlaneApi
from app.rules.dependencies import RuleSvc
from app.tenancy.router import OrgService, TeamSvc


def get_chat_model_factory(settings: Annotated[Settings, Depends(get_settings)]) -> ChatModelFactory:
    return lambda base_url, api_key, model: chat_model(settings, base_url=base_url, api_key=api_key, model=model)


def get_assistant_settings_service(
    session: Annotated[Session, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_settings)],
    model_factory: Annotated[ChatModelFactory, Depends(get_chat_model_factory)],
) -> AssistantSettingsService:
    return AssistantSettingsService(session, settings=settings, model_factory=model_factory)


AssistantSettingsSvc = Annotated[AssistantSettingsService, Depends(get_assistant_settings_service)]


@lru_cache
def _build_rate_limiter() -> RateLimiter:
    settings = get_settings()
    return rate_limiter(
        settings, limit=settings.assistant_rate_limit_per_minute, window_seconds=60, prefix="assistant_rl"
    )


def get_assistant_rate_limiter() -> RateLimiter:
    return _build_rate_limiter()


def enforce_rate_limit(
    current_user: CurrentUser, limiter: Annotated[RateLimiter, Depends(get_assistant_rate_limiter)]
) -> None:
    """Each member's questions per minute, over all their organizations."""
    if not limiter.allow(str(current_user.id)):
        RATE_LIMITED.labels(limiter="assistant").inc()
        raise AppError(
            "rate_limited",
            "You are asking too fast. Please wait a moment.",
            status_code=429,
            headers={"Retry-After": str(retry_after_seconds(limiter))},
        )


def get_answer_slots() -> AnswerSlots:
    return ANSWER_SLOTS


Slots = Annotated[AnswerSlots, Depends(get_answer_slots)]


def get_tool_services(
    session: Annotated[Session, Depends(get_db)],
    data_plane: Annotated[DataPlaneApi | None, Depends(get_data_plane_api)],
    fleet: FleetSvc,
    rules: RuleSvc,
    deployments: DeploymentSvc,
    software: DeviceSoftwareSvc,
    device_actions: ActionSvc,
    organizations: OrgService,
    teams: TeamSvc,
    artifacts: ArtifactSvc,
) -> ToolServices:
    return ToolServices(
        authz=AuthzService(session),
        fleet=fleet,
        rules=rules,
        deployments=deployments,
        software=software,
        device_actions=device_actions,
        organizations=organizations,
        teams=teams,
        artifacts=artifacts,
        audit=AuditRecorder(session),
        data_plane=data_plane,
        docs=get_docs_index(),
    )


def get_chat_service(
    session: Annotated[Session, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_settings)],
    provider: AssistantSettingsSvc,
    tools: Annotated[ToolServices, Depends(get_tool_services)],
    slots: Slots,
) -> ChatService:
    return ChatService(session, settings=settings, provider=provider, tools=tools, slots=slots)


ChatSvc = Annotated[ChatService, Depends(get_chat_service)]


def get_action_service(
    session: Annotated[Session, Depends(get_db)], tools: Annotated[ToolServices, Depends(get_tool_services)]
) -> ActionService:
    return ActionService(session, tools=tools)


ActionsSvc = Annotated[ActionService, Depends(get_action_service)]
