"""Service health for the console's System health page."""

from __future__ import annotations

import uuid
from functools import lru_cache
from typing import Annotated

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.adapters.alert_delivery import DirectAlertDelivery
from app.adapters.service_probes import service_probes
from app.core.config import Settings, get_settings
from app.core.database import get_db
from app.core.guarded_http import url_host
from app.identity.dependencies import require_platform_admin, require_platform_admin_token
from app.identity.models import User
from app.ports.alert_delivery import AlertDelivery
from app.system_health.history import ServiceHistory
from app.system_health.schemas import (
    AlertChannelCreate,
    AlertChannelList,
    AlertChannelResponse,
    AlertChannelTestResult,
    UptimeResponse,
)
from app.system_health.service import SystemHealthChecker, SystemHealthResponse

router = APIRouter(prefix="/api/v1/system", tags=["health"])


@lru_cache
def get_system_health_checker() -> SystemHealthChecker:
    settings = get_settings()
    if settings.compose_profiles is None:
        return SystemHealthChecker(service_probes(settings), profiles=None)
    profiles = frozenset(name.strip() for name in settings.compose_profiles.split(",") if name.strip())
    if url_host(settings.health_clickhouse_url) != "clickhouse":
        profiles |= {"clickhouse"}  # a ClickHouse of the operator's own: in use, without the profile
    return SystemHealthChecker(service_probes(settings), profiles=profiles)


# The token is checked without the database, so the page can still say that the database is down.
@router.get("/services", response_model=SystemHealthResponse, dependencies=[Depends(require_platform_admin_token)])
def list_services(
    checker: Annotated[SystemHealthChecker, Depends(get_system_health_checker)],
) -> SystemHealthResponse:
    """Which platform services work, with a plain description of each."""
    return checker.check()


def get_service_history(
    session: Annotated[Session, Depends(get_db)], settings: Annotated[Settings, Depends(get_settings)]
) -> ServiceHistory:
    return ServiceHistory(session, settings)


def get_alert_delivery(settings: Annotated[Settings, Depends(get_settings)]) -> AlertDelivery:
    return DirectAlertDelivery(settings)


History = Annotated[ServiceHistory, Depends(get_service_history)]
Delivery = Annotated[AlertDelivery, Depends(get_alert_delivery)]
Admin = Annotated[User, Depends(require_platform_admin)]


@router.get("/uptime", response_model=UptimeResponse)
def get_uptime(_admin: Admin, history: History, days: Annotated[int, Query(ge=1, le=90)] = 30) -> UptimeResponse:
    """Uptime per service and UTC day, and the problems in that time, newest first."""
    return history.uptime(days)


@router.get("/alert-channels", response_model=AlertChannelList)
def list_alert_channels(_admin: Admin, history: History, delivery: Delivery) -> AlertChannelList:
    """Who is told when a service fails or works again. Secrets are never returned."""
    return AlertChannelList(
        email_available=delivery.can_email(),
        channels=[AlertChannelResponse.model_validate(row) for row in history.channels()],
    )


@router.post("/alert-channels", response_model=AlertChannelResponse, status_code=status.HTTP_201_CREATED)
def add_alert_channel(admin: Admin, history: History, payload: AlertChannelCreate) -> AlertChannelResponse:
    return AlertChannelResponse.model_validate(history.add_channel(admin, payload))


@router.delete("/alert-channels/{channel_id}", status_code=status.HTTP_204_NO_CONTENT)
def remove_alert_channel(admin: Admin, history: History, channel_id: uuid.UUID) -> None:
    history.remove_channel(admin, channel_id)


@router.post("/alert-channels/{channel_id}/test", response_model=AlertChannelTestResult)
def test_alert_channel(
    _admin: Admin, history: History, delivery: Delivery, channel_id: uuid.UUID
) -> AlertChannelTestResult:
    """Send a test message now."""
    return history.test_channel(channel_id, delivery)
