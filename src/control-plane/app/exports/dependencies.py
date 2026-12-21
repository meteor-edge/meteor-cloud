"""FastAPI dependencies for data export APIs."""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.database import get_db
from app.exports.service import ExportService
from app.exports.worker_client import ExportWorkerClient


def get_export_worker_client(settings: Annotated[Settings, Depends(get_settings)]) -> ExportWorkerClient:
    return ExportWorkerClient(settings)


def get_export_service(
    session: Annotated[Session, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_settings)],
    worker: Annotated[ExportWorkerClient, Depends(get_export_worker_client)],
) -> ExportService:
    return ExportService(session, settings=settings, worker=worker)


ExportSvc = Annotated[ExportService, Depends(get_export_service)]
