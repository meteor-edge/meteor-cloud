"""Persistence for device_software rows."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import Row, and_, func, not_, or_, select
from sqlalchemy.orm import Session

from app.artifacts.models import Artifact
from app.deployments.kinds import WorkloadKind
from app.deployments.models import Deployment
from app.deployments.software_models import DeviceSoftware, SoftwareHealth, SoftwareSyncStatus
from app.devices.models import Device


class DeviceSoftwareRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def get_by_workload(
        self, *, device_id: uuid.UUID, workload_key: str, for_update: bool = False
    ) -> DeviceSoftware | None:
        statement = select(DeviceSoftware).where(
            DeviceSoftware.device_id == device_id,
            DeviceSoftware.workload_key == workload_key,
        )
        if for_update:
            # Writers of the desired state serialize on the row and read what the last one committed.
            statement = statement.with_for_update().execution_options(populate_existing=True)
        return self.session.scalar(statement)

    def by_device_for_workload(
        self, *, device_ids: list[uuid.UUID], workload_key: str
    ) -> dict[uuid.UUID, DeviceSoftware]:
        """One query for a workload's rows across many devices (Deploy detail)."""
        if not device_ids:
            return {}
        rows = self.session.scalars(
            select(DeviceSoftware).where(
                DeviceSoftware.device_id.in_(device_ids),
                DeviceSoftware.workload_key == workload_key,
            )
        )
        return {row.device_id: row for row in rows}

    def list_for_device(self, *, device_id: uuid.UUID) -> list[DeviceSoftware]:
        statement = (
            select(DeviceSoftware)
            .where(DeviceSoftware.device_id == device_id)
            .order_by(DeviceSoftware.workload_key.asc())
        )
        return list(self.session.scalars(statement).all())

    def apps_in_group(self, *, organization_id: uuid.UUID, group_id: uuid.UUID) -> list[Row[Any]]:
        """The apps on a group's devices, one row per app and Deploy, newest Deploy first."""
        problem = or_(
            DeviceSoftware.sync_status.in_([SoftwareSyncStatus.FAILED.value, SoftwareSyncStatus.ROLLED_BACK.value]),
            DeviceSoftware.health == SoftwareHealth.UNHEALTHY.value,
        )
        pending = DeviceSoftware.sync_status.in_([SoftwareSyncStatus.PENDING.value, SoftwareSyncStatus.UPDATING.value])
        statement = (
            select(
                DeviceSoftware.workload_key,
                Deployment.kind,
                Deployment.id.label("deployment_id"),
                Deployment.created_at.label("deployed_at"),
                Artifact.id.label("artifact_id"),
                Artifact.name,
                Artifact.version,
                func.count().label("devices"),
                func.count().filter(problem).label("problems"),
                func.count().filter(and_(pending, not_(problem))).label("pending"),
            )
            .join(Device, Device.id == DeviceSoftware.device_id)
            .join(
                Deployment,
                Deployment.id
                == func.coalesce(DeviceSoftware.desired_deployment_id, DeviceSoftware.installed_deployment_id),
            )
            .join(Artifact, Artifact.id == Deployment.artifact_id)
            .where(
                DeviceSoftware.organization_id == organization_id,
                Device.device_group_id == group_id,
                DeviceSoftware.kind != WorkloadKind.OS_UPDATE.value,
                DeviceSoftware.sync_status != SoftwareSyncStatus.UNINSTALLING.value,
            )
            .group_by(DeviceSoftware.workload_key, Deployment.id, Artifact.id)
            .order_by(Deployment.created_at.desc(), Deployment.id)
        )
        return list(self.session.execute(statement).all())

    def create(self, row: DeviceSoftware) -> DeviceSoftware:
        self.session.add(row)
        self.session.flush()
        return row
