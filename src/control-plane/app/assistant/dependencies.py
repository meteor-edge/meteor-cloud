"""FastAPI dependencies for the assistant API."""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends
from sqlalchemy.orm import Session

from app.adapters import chat_model
from app.assistant.settings import AssistantSettingsService, ChatModelFactory
from app.core.config import Settings, get_settings
from app.core.database import get_db


def get_chat_model_factory(settings: Annotated[Settings, Depends(get_settings)]) -> ChatModelFactory:
    return lambda base_url, api_key, model: chat_model(settings, base_url=base_url, api_key=api_key, model=model)


def get_assistant_settings_service(
    session: Annotated[Session, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_settings)],
    model_factory: Annotated[ChatModelFactory, Depends(get_chat_model_factory)],
) -> AssistantSettingsService:
    return AssistantSettingsService(session, settings=settings, model_factory=model_factory)


AssistantSettingsSvc = Annotated[AssistantSettingsService, Depends(get_assistant_settings_service)]
