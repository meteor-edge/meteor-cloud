"""Request and response bodies of the assistant API."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator


def _blank_to_none(value: str | None) -> str | None:
    return (value or "").strip() or None


class AssistantStatus(BaseModel):
    """Whether the console shows Meteora to this member."""

    available: bool
    # Whether the last request to the provider worked. Null: none yet with these settings.
    connected: bool | None
    can_manage: bool


class ProviderFields(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Null or blank: the default.
    base_url: str | None = Field(default=None, max_length=512)
    model: str | None = Field(default=None, max_length=200)
    # Write only. Left out: keep the saved key.
    api_key: SecretStr | None = Field(default=None, max_length=512)

    @field_validator("base_url", "model")
    @classmethod
    def _strip(cls, value: str | None) -> str | None:
        return _blank_to_none(value)

    @field_validator("api_key")
    @classmethod
    def _clean_key(cls, value: SecretStr | None) -> SecretStr | None:
        key = _blank_to_none(value.get_secret_value()) if value is not None else None
        if key is None:
            return None
        # It goes into an HTTP header.
        if not key.isascii() or not key.isprintable() or " " in key:
            raise ValueError("The API key has characters that keys cannot have.")
        return SecretStr(key)


class SettingsUpdate(ProviderFields):
    """Fields that are left out keep their value."""

    enabled: bool | None = None
    clear_api_key: bool = False
    daily_token_budget: int | None = Field(default=None, ge=0, le=10**12)


class SettingsResponse(BaseModel):
    enabled: bool
    available: bool
    connected: bool | None
    base_url: str | None
    model: str | None
    default_base_url: str
    default_model: str
    api_key_set: bool
    api_key_last4: str | None
    daily_token_budget: int | None
    default_daily_token_budget: int
    tokens_used_today: int
    updated_at: datetime | None


class ProviderTestResult(BaseModel):
    ok: bool
    error: str | None = None


# ---- conversations --------------------------------------------------------------


class ConversationSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    title: str
    created_at: datetime
    updated_at: datetime


class ActionField(BaseModel):
    label: str
    value: str


class ActionView(BaseModel):
    """A card: a change the assistant prepared, which runs when it is confirmed."""

    id: uuid.UUID
    title: str
    fields: list[ActionField]
    danger: bool
    # running: confirmed, and the outcome is not known (yet).
    status: Literal["pending", "running", "done", "failed", "cancelled", "expired"]
    error: str | None
    # Console page of what was changed, below /organizations/<id>.
    path: str | None
    note: str | None = None
    # Only in the answer to the confirmation that created it.
    secret: str | None = Field(default=None, repr=False)
    expires_at: datetime


class MessageView(BaseModel):
    id: uuid.UUID
    role: Literal["user", "assistant"]
    # Markdown for an answer, plain text for a question.
    content: str
    # What the answer is based on: the names of the tools it used.
    tools: list[str] = Field(default_factory=list)
    # Changes proposed with this answer.
    actions: list[ActionView] = Field(default_factory=list)
    created_at: datetime


class ConversationDetail(ConversationSummary):
    # A question is being answered now, for example in another tab.
    busy: bool
    messages: list[MessageView]


class QuestionRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    content: str = Field(min_length=1, max_length=4000)
    # The console page the user has open, so "this device" means something.
    page: str | None = Field(default=None, max_length=300, pattern=r"^/[A-Za-z0-9/_.\-]*$")

    @field_validator("content")
    @classmethod
    def _storable(cls, value: str) -> str:
        if "\x00" in value:
            raise ValueError("must not contain NUL characters")
        return value


class AnswerResponse(BaseModel):
    messages: list[MessageView]
