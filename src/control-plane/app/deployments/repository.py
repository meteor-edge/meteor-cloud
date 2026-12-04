"""Persistence for Deploy history and per-device progress."""

from __future__ import annotations

import uuid

from sqlalchemy import Select, func, select
from sqlalchemy.orm import Session, aliased

from app.artifacts.models import Artifact
from app.deployments.models import (
    Deployment,
    DeploymentDevice,
    DeploymentDeviceStatus,
    DeploymentStatus,
)


class DeploymentRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def create(self, deployment: Deployment) -> Deployment:
        self.session.add(deployment)
        self.session.flush()
        return deployment

    def create_device(self, row: DeploymentDevice) -> DeploymentDevice:
        self.session.add(row)
        self.session.flush()
        return row

    def get(self, *, organization_id: uuid.UUID, deployment_id: uuid.UUID) -> Deployment | None:
        return self.session.scalar(
            select(Deployment).where(
                Deployment.id == deployment_id,
                Deployment.organization_id == organization_id,
            )
        )

    def list_paginated(
        self,
        *,
        organization_id: uuid.UUID,
        status: str | None = None,
        artifact_id: uuid.UUID | None = None,
        artifact_name: str | None = None,
        device_id: uuid.UUID | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[Deployment], int]:
        statement: Select[tuple[Deployment]] = select(Deployment).where(Deployment.organization_id == organization_id)
        if status is not None:
            statement = statement.where(Deployment.status == status)
        if artifact_id is not None:
            statement = statement.where(Deployment.artifact_id == artifact_id)
        if artifact_name is not None:
            # Every version of the artifact: its track of Deploys and rollbacks.
            statement = statement.where(
                Deployment.artifact_id.in_(
                    select(Artifact.id).where(
                        Artifact.organization_id == organization_id,
                        func.lower(Artifact.name) == artifact_name.strip().lower(),
                    )
                )
            )
        if device_id is not None:
            statement = statement.where(
                Deployment.id.in_(select(DeploymentDevice.deployment_id).where(DeploymentDevice.device_id == device_id))
            )

        total = int(self.session.scalar(select(func.count()).select_from(statement.subquery())) or 0)
        statement = (
            statement.order_by(Deployment.created_at.desc(), Deployment.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        return list(self.session.scalars(statement).all()), total

    def previous_versions(self, *, deployment_id: uuid.UUID) -> list[tuple[uuid.UUID, str, str, int]]:
        """(Deploy, artifact name, version, devices) its devices ran before it, most devices first."""
        previous = aliased(Deployment)
        rows = self.session.execute(
            select(previous.id, Artifact.name, Artifact.version, func.count())
            .select_from(DeploymentDevice)
            .join(previous, previous.id == DeploymentDevice.previous_deployment_id)
            .join(Artifact, Artifact.id == previous.artifact_id)
            .where(DeploymentDevice.deployment_id == deployment_id)
            .group_by(previous.id, Artifact.name, Artifact.version, previous.created_at)
            .order_by(func.count().desc(), previous.created_at.desc())
        ).all()
        return [(row[0], row[1], row[2], int(row[3])) for row in rows]

    def list_devices(self, *, deployment_id: uuid.UUID) -> list[DeploymentDevice]:
        return list(
            self.session.scalars(
                select(DeploymentDevice)
                .where(DeploymentDevice.deployment_id == deployment_id)
                .order_by(DeploymentDevice.created_at.asc(), DeploymentDevice.id.asc())
            ).all()
        )

    def count_by_status(self, *, deployment_id: uuid.UUID) -> dict[str, int]:
        rows = self.session.execute(
            select(DeploymentDevice.status, func.count())
            .where(DeploymentDevice.deployment_id == deployment_id)
            .group_by(DeploymentDevice.status)
        ).all()
        return {str(status): int(count) for status, count in rows}

    def list_active_for_device(
        self,
        *,
        organization_id: uuid.UUID,
        device_id: uuid.UUID,
        deployment_id: uuid.UUID,
    ) -> list[DeploymentDevice]:
        """Open progress rows for this device on ``deployment_id`` (the device's desired Deploy).

        timed_out is included so a late report still records the outcome.
        """
        open_statuses = (
            DeploymentDeviceStatus.PENDING.value,
            DeploymentDeviceStatus.UPDATING.value,
            DeploymentDeviceStatus.TIMED_OUT.value,
        )
        return list(
            self.session.scalars(
                select(DeploymentDevice)
                .join(Deployment, Deployment.id == DeploymentDevice.deployment_id)
                .where(
                    Deployment.organization_id == organization_id,
                    Deployment.id == deployment_id,
                    DeploymentDevice.device_id == device_id,
                    DeploymentDevice.status.in_(open_statuses),
                )
            ).all()
        )

    def list_in_progress_for_device(
        self,
        *,
        organization_id: uuid.UUID,
        device_id: uuid.UUID,
    ) -> list[Deployment]:
        """In-progress deployments that include this device (any row status)."""
        return list(
            self.session.scalars(
                select(Deployment)
                .join(DeploymentDevice, DeploymentDevice.deployment_id == Deployment.id)
                .where(
                    Deployment.organization_id == organization_id,
                    Deployment.status == DeploymentStatus.IN_PROGRESS.value,
                    DeploymentDevice.device_id == device_id,
                )
                .distinct()
            ).all()
        )
