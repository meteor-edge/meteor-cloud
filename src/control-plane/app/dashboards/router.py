"""Organization routes for dashboards, the metrics they can show, and panel data."""

from __future__ import annotations

import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.applications.dependencies import get_data_plane_api
from app.core.database import get_db
from app.dashboards.models import Dashboard
from app.dashboards.schemas import (
    DashboardCreate,
    DashboardResponse,
    DashboardSummary,
    DashboardUpdate,
    MetricList,
    MetricRetention,
    PanelData,
    PanelDataRequest,
)
from app.dashboards.service import DashboardService
from app.identity.dependencies import CurrentUser
from app.ports.data_plane import DataPlaneApi

router = APIRouter(prefix="/api/v1/organizations/{organization_id}", tags=["dashboards"])


def get_dashboard_service(
    session: Annotated[Session, Depends(get_db)],
    data_plane: Annotated[DataPlaneApi | None, Depends(get_data_plane_api)],
) -> DashboardService:
    return DashboardService(session, data_plane=data_plane)


DashboardSvc = Annotated[DashboardService, Depends(get_dashboard_service)]


@router.get("/dashboards", response_model=list[DashboardSummary])
def list_dashboards(
    organization_id: uuid.UUID, current_user: CurrentUser, service: DashboardSvc
) -> list[DashboardSummary]:
    return service.list_dashboards(actor=current_user, organization_id=organization_id)


@router.post("/dashboards", response_model=DashboardResponse, status_code=201)
def create_dashboard(
    organization_id: uuid.UUID, current_user: CurrentUser, service: DashboardSvc, payload: DashboardCreate
) -> Dashboard:
    return service.create_dashboard(actor=current_user, organization_id=organization_id, payload=payload)


@router.post("/dashboards/panel-data", response_model=PanelData)
def panel_data(
    organization_id: uuid.UUID, current_user: CurrentUser, service: DashboardSvc, payload: PanelDataRequest
) -> PanelData:
    """What a panel shows now. The panel is in the request, so one being edited can be previewed."""
    return service.panel_data(actor=current_user, organization_id=organization_id, request=payload)


@router.get("/dashboards/{dashboard_id}", response_model=DashboardResponse)
def get_dashboard(
    organization_id: uuid.UUID, dashboard_id: uuid.UUID, current_user: CurrentUser, service: DashboardSvc
) -> Dashboard:
    return service.get_dashboard(actor=current_user, organization_id=organization_id, dashboard_id=dashboard_id)


@router.put("/dashboards/{dashboard_id}", response_model=DashboardResponse)
def update_dashboard(
    organization_id: uuid.UUID,
    dashboard_id: uuid.UUID,
    current_user: CurrentUser,
    service: DashboardSvc,
    payload: DashboardUpdate,
) -> Dashboard:
    return service.update_dashboard(
        actor=current_user, organization_id=organization_id, dashboard_id=dashboard_id, payload=payload
    )


@router.delete("/dashboards/{dashboard_id}", status_code=204)
def delete_dashboard(
    organization_id: uuid.UUID, dashboard_id: uuid.UUID, current_user: CurrentUser, service: DashboardSvc
) -> None:
    service.delete_dashboard(actor=current_user, organization_id=organization_id, dashboard_id=dashboard_id)


@router.get("/metrics", response_model=MetricList)
def list_metrics(
    organization_id: uuid.UUID,
    current_user: CurrentUser,
    service: DashboardSvc,
    search: Annotated[str, Query(max_length=200)] = "",
    device_id: uuid.UUID | None = None,
    device_group_id: uuid.UUID | None = None,
    source: Literal["device", "app"] | None = None,
    application_id: uuid.UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> MetricList:
    """Numbers the organization's devices and apps reported in the last 30 days, to pick from."""
    return service.list_metrics(
        actor=current_user,
        organization_id=organization_id,
        search=search,
        device_id=device_id,
        device_group_id=device_group_id,
        source=source,
        application_id=application_id,
        limit=limit,
    )


@router.get("/metrics/retention", response_model=MetricRetention)
def metric_retention(organization_id: uuid.UUID, current_user: CurrentUser, service: DashboardSvc) -> MetricRetention:
    """How many days metrics are kept, so a range is only offered where data can be."""
    return service.metric_retention(actor=current_user, organization_id=organization_id)
