"""Organization routes for data export destinations and exports."""

from __future__ import annotations

import uuid

from fastapi import APIRouter

from app.exports.dependencies import ExportSvc
from app.exports.schemas import (
    ConnectionTestResult,
    DestinationConnection,
    DestinationCreate,
    DestinationResponse,
    DestinationUpdate,
    ExportCapabilities,
    ExportCreate,
    ExportReexport,
    ExportResponse,
    ExportUpdate,
)
from app.identity.dependencies import CurrentUser

router = APIRouter(prefix="/api/v1/organizations/{organization_id}", tags=["exports"])


@router.get("/exports/capabilities", response_model=ExportCapabilities)
def export_capabilities(organization_id: uuid.UUID, current_user: CurrentUser, service: ExportSvc):
    return ExportCapabilities(available=service.capabilities(actor=current_user, organization_id=organization_id))


@router.get("/export-destinations", response_model=list[DestinationResponse])
def list_destinations(organization_id: uuid.UUID, current_user: CurrentUser, service: ExportSvc):
    return service.list_destinations(actor=current_user, organization_id=organization_id)


@router.post("/export-destinations/test", response_model=ConnectionTestResult)
def test_connection(
    organization_id: uuid.UUID, current_user: CurrentUser, service: ExportSvc, payload: DestinationConnection
):
    return service.test_connection(actor=current_user, organization_id=organization_id, payload=payload)


@router.post("/export-destinations", response_model=DestinationResponse, status_code=201)
def create_destination(
    organization_id: uuid.UUID, current_user: CurrentUser, service: ExportSvc, payload: DestinationCreate
):
    return service.create_destination(actor=current_user, organization_id=organization_id, payload=payload)


@router.get("/export-destinations/{destination_id}", response_model=DestinationResponse)
def get_destination(
    organization_id: uuid.UUID, destination_id: uuid.UUID, current_user: CurrentUser, service: ExportSvc
):
    return service.get_destination(actor=current_user, organization_id=organization_id, destination_id=destination_id)


@router.patch("/export-destinations/{destination_id}", response_model=DestinationResponse)
def update_destination(
    organization_id: uuid.UUID,
    destination_id: uuid.UUID,
    current_user: CurrentUser,
    service: ExportSvc,
    payload: DestinationUpdate,
):
    return service.update_destination(
        actor=current_user, organization_id=organization_id, destination_id=destination_id, payload=payload
    )


@router.post("/export-destinations/{destination_id}/test", response_model=ConnectionTestResult)
def retest_destination(
    organization_id: uuid.UUID, destination_id: uuid.UUID, current_user: CurrentUser, service: ExportSvc
):
    return service.retest_destination(
        actor=current_user, organization_id=organization_id, destination_id=destination_id
    )


@router.delete("/export-destinations/{destination_id}", status_code=204)
def delete_destination(
    organization_id: uuid.UUID, destination_id: uuid.UUID, current_user: CurrentUser, service: ExportSvc
) -> None:
    service.delete_destination(actor=current_user, organization_id=organization_id, destination_id=destination_id)


@router.get("/exports", response_model=list[ExportResponse])
def list_exports(
    organization_id: uuid.UUID,
    current_user: CurrentUser,
    service: ExportSvc,
    application_id: uuid.UUID | None = None,
):
    return service.list_exports(actor=current_user, organization_id=organization_id, application_id=application_id)


@router.post("/exports", response_model=ExportResponse, status_code=201)
def create_export(organization_id: uuid.UUID, current_user: CurrentUser, service: ExportSvc, payload: ExportCreate):
    return service.create_export(actor=current_user, organization_id=organization_id, payload=payload)


@router.get("/exports/{export_id}", response_model=ExportResponse)
def get_export(organization_id: uuid.UUID, export_id: uuid.UUID, current_user: CurrentUser, service: ExportSvc):
    return service.get_export(actor=current_user, organization_id=organization_id, export_id=export_id)


@router.patch("/exports/{export_id}", response_model=ExportResponse)
def update_export(
    organization_id: uuid.UUID,
    export_id: uuid.UUID,
    current_user: CurrentUser,
    service: ExportSvc,
    payload: ExportUpdate,
):
    return service.update_export(
        actor=current_user, organization_id=organization_id, export_id=export_id, payload=payload
    )


@router.post("/exports/{export_id}/activate", response_model=ExportResponse)
def activate_export(
    organization_id: uuid.UUID, export_id: uuid.UUID, current_user: CurrentUser, service: ExportSvc
):
    return service.activate_export(actor=current_user, organization_id=organization_id, export_id=export_id)


@router.post("/exports/{export_id}/reexport", response_model=ExportResponse)
def reexport(
    organization_id: uuid.UUID,
    export_id: uuid.UUID,
    payload: ExportReexport,
    current_user: CurrentUser,
    service: ExportSvc,
):
    """Write every window from a past time on again (replaces those files in the bucket)."""
    return service.reexport(
        actor=current_user, organization_id=organization_id, export_id=export_id, from_time=payload.from_time
    )


@router.post("/exports/{export_id}/pause", response_model=ExportResponse)
def pause_export(organization_id: uuid.UUID, export_id: uuid.UUID, current_user: CurrentUser, service: ExportSvc):
    return service.pause_export(actor=current_user, organization_id=organization_id, export_id=export_id)


@router.delete("/exports/{export_id}", status_code=204)
def delete_export(
    organization_id: uuid.UUID, export_id: uuid.UUID, current_user: CurrentUser, service: ExportSvc
) -> None:
    service.delete_export(actor=current_user, organization_id=organization_id, export_id=export_id)
