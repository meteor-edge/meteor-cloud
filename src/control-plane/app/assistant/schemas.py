"""Request and response bodies of the assistant API."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator


def _blank_to_none(value: str | None) -> str | None:
    return (value or "").strip() or None


class AssistantStatus(BaseModel):
    """Whether the console shows Ask AI to this member."""

    available: bool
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
