"""Uptime, past problems and alert channels, for platform admins."""

from __future__ import annotations

import uuid
from datetime import date, datetime

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.rules.schemas import IntegrationKind, IntegrationUrl, Recipients, check_integration


class UptimeDay(BaseModel):
    day: date
    # None: nothing was checked that day (UTC).
    percent: float | None


class ServiceUptime(BaseModel):
    key: str
    percent: float | None
    days: list[UptimeDay]


class IncidentResponse(BaseModel):
    id: uuid.UUID
    service_key: str
    name: str
    started_at: datetime
    ended_at: datetime | None


class UptimeResponse(BaseModel):
    monitoring: bool
    services: list[ServiceUptime]
    incidents: list[IncidentResponse]


class AlertChannelCreate(BaseModel):
    kind: IntegrationKind
    url: IntegrationUrl | None = None
    recipients: Recipients | None = None
    chat_id: str | None = Field(default=None, max_length=80)
    # The bot token (telegram only).
    secret: str | None = Field(default=None, min_length=1, max_length=512)

    @model_validator(mode="after")
    def _kind(self) -> AlertChannelCreate:
        check_integration(self.kind, url=self.url, recipients=self.recipients, chat_id=self.chat_id, secret=self.secret)
        if self.url is not None:
            if self.secret:
                raise ValueError("secret does not apply to this kind")
            if self.url.scheme != "https" or self.url.username or self.url.password:
                raise ValueError("url must use https and hold no user or password")
        return self


class AlertChannelResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    kind: IntegrationKind
    label: str
    created_at: datetime


class AlertChannelList(BaseModel):
    # Whether this installation has a mail server for the email kind.
    email_available: bool
    channels: list[AlertChannelResponse]


class AlertChannelTestResult(BaseModel):
    delivered: bool
    # With delivered: only some recipients got it.
    error: str | None = None
