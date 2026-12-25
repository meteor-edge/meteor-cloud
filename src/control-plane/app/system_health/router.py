"""Service health for the console's System health page."""

from __future__ import annotations

from functools import lru_cache
from typing import Annotated

from fastapi import APIRouter, Depends

from app.adapters.service_probes import service_probes
from app.core.config import get_settings
from app.core.guarded_http import url_host
from app.identity.dependencies import require_platform_admin_token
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
