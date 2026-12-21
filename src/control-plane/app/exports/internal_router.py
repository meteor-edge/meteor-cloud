"""Internal routes for the data plane's export-worker. Not a user API."""

from __future__ import annotations

import hmac
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Response

from app.core.config import Settings, get_settings
from app.core.exceptions import UnauthorizedError
from app.exports.dependencies import ExportSvc
from app.exports.schemas import ExportFailure, ExportProgress, ExportsSnapshot


def _require_worker_token(
    settings: Annotated[Settings, Depends(get_settings)],
    x_export_worker_token: Annotated[str | None, Header()] = None,
) -> None:
    """Only the export-worker: its own token, never the token the other data-plane services share."""
    expected = settings.export_worker_token
    if not expected or not hmac.compare_digest(x_export_worker_token or "", expected):
        raise UnauthorizedError("export_worker_forbidden", "Invalid export-worker token.")


router = APIRouter(
    prefix="/internal/exports",
    tags=["internal-exports"],
    include_in_schema=False,
    dependencies=[Depends(_require_worker_token)],
)


@router.get("/snapshot", response_model=ExportsSnapshot)
def exports_snapshot(
    service: ExportSvc,
    response: Response,
    if_none_match: Annotated[str | None, Header()] = None,
) -> ExportsSnapshot | Response:
    """Running exports and their destinations (with keys). ``If-None-Match`` gives 304."""
    snapshot = service.snapshot()
    etag = f'"{snapshot.version}"'
    if if_none_match == etag:
        return Response(status_code=304, headers={"ETag": etag})
    response.headers["ETag"] = etag
    response.headers["Cache-Control"] = "no-store"
    return snapshot


@router.post("/{export_id}/progress", status_code=204)
def export_progress(export_id: uuid.UUID, service: ExportSvc, payload: ExportProgress) -> None:
    """A window was written: move the watermark, add to the totals, clear a failure."""
    service.report_progress(export_id, payload)


@router.post("/{export_id}/failure", status_code=204)
def export_failure(export_id: uuid.UUID, service: ExportSvc, payload: ExportFailure) -> None:
    """A window could not be written: keep the error and show the export as failing."""
    service.report_failure(export_id, payload)
