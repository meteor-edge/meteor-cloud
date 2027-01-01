"""Persistence for device_software rows."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import Row, case, func, select
from sqlalchemy.dialects.postgresql import aggregate_order_by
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
        """The apps on a group's devices, one row per app and artifact version, the most used version first."""
        installing = DeviceSoftware.sync_status.in_(
            [SoftwareSyncStatus.PENDING.value, SoftwareSyncStatus.UPDATING.value]
        )
        # While it installs, the health is still the one of the version before.
        state = case(
            (installing, "pending"),
            (
                DeviceSoftware.sync_status.in_([SoftwareSyncStatus.FAILED.value, SoftwareSyncStatus.ROLLED_BACK.value]),
                "problem",
            ),
            (DeviceSoftware.stopped_by_user, "stopped"),
            (DeviceSoftware.health == SoftwareHealth.UNHEALTHY.value, "problem"),
            (DeviceSoftware.health == SoftwareHealth.HEALTHY.value, "healthy"),
            else_="unknown",
        )
        rows = (
            select(
                DeviceSoftware.workload_key,
                state.label("state"),
                Deployment.id.label("deployment_id"),
                Deployment.kind,
                Deployment.created_at,
                Deployment.artifact_id,
            )
            .join(Device, Device.id == DeviceSoftware.device_id)
            .join(
                Deployment,
                Deployment.id
                == func.coalesce(DeviceSoftware.desired_deployment_id, DeviceSoftware.installed_deployment_id),
            )
            .where(
                DeviceSoftware.organization_id == organization_id,
                Device.device_group_id == group_id,
                DeviceSoftware.kind != WorkloadKind.OS_UPDATE.value,
                DeviceSoftware.sync_status != SoftwareSyncStatus.UNINSTALLING.value,
            )
            .subquery()
        )
        by_age = rows.c.created_at.desc()
        # One version can be several artifacts, one for each device type. Each earlier content of a tag
        # that was pushed again is a version of its own.
        earlier_content = case((Artifact.tag_moved_at.is_not(None), Artifact.id))
        devices, deployed_at = func.count(), func.max(rows.c.created_at)
        statement = (
            select(
                rows.c.workload_key,
                rows.c.kind,
                func.array_agg(aggregate_order_by(rows.c.deployment_id, by_age))[1].label("deployment_id"),
                deployed_at.label("deployed_at"),
                func.array_agg(aggregate_order_by(rows.c.artifact_id, by_age))[1].label("artifact_id"),
                Artifact.name,
                Artifact.version,
                devices.label("devices"),
                func.count().filter(rows.c.state == "pending").label("pending"),
                func.count().filter(rows.c.state == "problem").label("problems"),
                func.count().filter(rows.c.state == "stopped").label("stopped"),
                func.count().filter(rows.c.state == "healthy").label("healthy"),
            )
            .join(Artifact, Artifact.id == rows.c.artifact_id)
            .group_by(rows.c.workload_key, rows.c.kind, Artifact.name, Artifact.version, earlier_content)
            .order_by(rows.c.workload_key, devices.desc(), deployed_at.desc())
        )
        return list(self.session.execute(statement).all())

    def create(self, row: DeviceSoftware) -> DeviceSoftware:
        self.session.add(row)
        self.session.flush()
        return row
