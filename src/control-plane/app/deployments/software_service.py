"""Desired vs installed software on devices."""

from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.artifacts.kinds import ArtifactSource
from app.artifacts.models import Artifact
from app.artifacts.repository import ArtifactRepository
from app.authorization.service import AuthzService
from app.core.exceptions import NotFoundError
from app.deployments.models import Deployment, DeploymentDevice, DeploymentStatus
from app.deployments.snapshot_schemas import WorkloadSnapshot
from app.deployments.software_models import DeviceSoftware, SoftwareHealth, SoftwareSyncStatus
from app.deployments.software_repository import DeviceSoftwareRepository
from app.deployments.software_schemas import (
    DeploySummary,
    DesiredSoftwareItem,
    DeviceSoftwareDetailResponse,
    DeviceSoftwareResponse,
    GroupApp,
    NewerVersion,
    SoftwareDisk,
    SoftwareReportItem,
)
from app.deployments.uninstall import uninstall_owners
from app.device_actions.models import KIND_WORKLOAD_UNINSTALL, DeviceAction
from app.devices.models import Device
from app.devices.repository import DeviceGroupRepository, DeviceRepository
from app.identity.models import User
from app.signing.service import SigningService

# How an agent without ``applied_revision`` says it refused an older revision (deploy/reconcile.go).
_STALE_REVISION = re.compile(r"^Desired revision (\d+) is older than applied revision (\d+); refusing rollback\.$")


def stale_refusal(report: SoftwareReportItem) -> tuple[int | None, int] | None:
    """(refused revision, applied revision) when the report refuses an older desired revision.

    Agents without ``applied_revision`` say both only in the message; the refused revision is
    None when the report does not say which it is about.
    """
    if report.applied_revision is not None:
        return report.revision, report.applied_revision
    match = _STALE_REVISION.match(report.last_error or "") if report.sync_status == SoftwareSyncStatus.FAILED else None
    if not match or int(match[2]) > 2**31 - 2:
        return None
    return int(match[1]), int(match[2])


def signed_desired_payload(device_id: uuid.UUID, item: DesiredSoftwareItem) -> dict[str, Any]:
    """The fields a signature covers. Must match ``signing.DesiredPayload`` in the Go agent."""
    return {
        "device_id": str(device_id),
        "workload_key": item.workload_key,
        "kind": str(item.kind.value if hasattr(item.kind, "value") else item.kind),
        "deployment_id": str(item.deployment_id),
        "artifact_version": item.artifact_version,
        "artifact_id": str(item.artifact_id) if item.artifact_id else None,
        "artifact_sha256": item.artifact_sha256,
        "revision": item.revision,
        "spec": item.spec,
    }


def _disk(snapshot: dict[str, Any] | None) -> SoftwareDisk | None:
    if not snapshot or snapshot["kind"] == "systemd":
        return None
    containers, volumes = snapshot["containers"], snapshot["volumes"]
    if all(c.get("size_rw") is None for c in containers) and all(v["size"] is None for v in volumes):
        return None  # not measured yet
    return SoftwareDisk(
        images=sum(image["size"] for image in snapshot["images"]),
        data=sum(volume["size"] or 0 for volume in volumes)
        + sum(container.get("size_rw") or 0 for container in containers),
        logs=sum(container.get("log_size") or 0 for container in containers),
    )


class DeviceSoftwareService:
    def __init__(self, session: Session) -> None:
        self.session = session
        self.software = DeviceSoftwareRepository(session)
        self.devices = DeviceRepository(session)
        self.authz = AuthzService(session)
        self.artifacts = ArtifactRepository(session)

    def _deployed(
        self, organization_id: uuid.UUID, deployment_id: uuid.UUID | None
    ) -> tuple[Deployment, Artifact] | None:
        """The Deploy and its artifact version, or None."""
        if deployment_id is None:
            return None
        deployment = self.session.get(Deployment, deployment_id)
        if deployment is None or deployment.organization_id != organization_id:
            return None
        artifact = self.session.get(Artifact, deployment.artifact_id)
        return (deployment, artifact) if artifact is not None else None

    def _summary(self, organization_id: uuid.UUID, deployment_id: uuid.UUID | None) -> DeploySummary | None:
        found = self._deployed(organization_id, deployment_id)
        if found is None:
            return None
        deployment, artifact = found
        return DeploySummary(
            deployment_id=deployment.id,
            deployment_name=deployment.name,
            artifact_id=artifact.id,
            name=artifact.name,
            version=artifact.version,
            kind=deployment.kind,
            deployed_at=deployment.created_at,
            hub_app=artifact.hub_app,
        )

    def _newer(self, row: DeviceSoftware) -> NewerVersion | None:
        """A version uploaded after the one this workload is deployed with, that its device can run."""
        found = self._deployed(row.organization_id, row.desired_deployment_id)
        if found is None:
            return None
        _, current = found
        device = self.session.get(Device, row.device_id)
        newest = self.artifacts.newest_version(current, device_type_id=device.device_type_id if device else None)
        if newest is None or newest.id == current.id or newest.created_at <= current.created_at:
            return None
        return NewerVersion(artifact_id=newest.id, version=newest.version)

    def _has_previous(self, row: DeviceSoftware) -> bool:
        return (
            self.session.scalar(
                select(DeploymentDevice.id).where(
                    DeploymentDevice.deployment_id == row.desired_deployment_id,
                    DeploymentDevice.device_id == row.device_id,
                    DeploymentDevice.previous_deployment_id.is_not(None),
                )
            )
            is not None
        )

    def _to_response(self, row: DeviceSoftware) -> DeviceSoftwareResponse:
        return DeviceSoftwareResponse(
            id=row.id,
            organization_id=row.organization_id,
            device_id=row.device_id,
            workload_key=row.workload_key,
            kind=row.kind,
            desired_deployment_id=row.desired_deployment_id,
            desired_revision=row.desired_revision,
            desired_spec=row.desired_spec,
            desired=self._summary(row.organization_id, row.desired_deployment_id),
            installed_deployment_id=row.installed_deployment_id,
            installed_version=row.installed_version,
            installed=self._summary(row.organization_id, row.installed_deployment_id),
            newer=self._newer(row),
            has_previous=self._has_previous(row),
            uninstall_deployment_id=(
                row.desired_deployment_id
                or uninstall_owners(self.session, [row]).get(row.device_id)
                or row.installed_deployment_id
            ),
            health=row.health,
            sync_status=row.sync_status,
            progress_percent=row.progress_percent,
            attempt_count=row.attempt_count,
            last_error=row.last_error,
            stopped_by_user=row.stopped_by_user,
            phase=row.phase,
            disk=_disk(row.snapshot),
            reported_at=row.reported_at,
            created_at=row.created_at,
            updated_at=row.updated_at,
        )

    def list_for_device_operator(
        self,
        *,
        actor: User,
        organization_id: uuid.UUID,
        device_id: uuid.UUID,
    ) -> list[DeviceSoftwareResponse]:
        membership = self.authz.require_membership(user_id=actor.id, organization_id=organization_id)
        device = self.devices.get(organization_id=organization_id, device_id=device_id)
        if device is None:
            raise NotFoundError("device_not_found", "Device was not found.")
        self.authz.require(membership, "device.read", device_group_id=device.device_group_id)
        return [self._to_response(row) for row in self.software.list_for_device(device_id=device_id)]

    def apps_in_group(self, *, actor: User, organization_id: uuid.UUID, group_id: uuid.UUID) -> list[GroupApp]:
        """The apps on a group's devices, whichever Deploy they came with, by name."""
        membership = self.authz.require_membership(user_id=actor.id, organization_id=organization_id)
        self.authz.require(membership, "device.read", device_group_id=group_id)
        if DeviceGroupRepository(self.session).get(organization_id=organization_id, group_id=group_id) is None:
            raise NotFoundError("device_group_not_found", "Device group was not found.")
        apps: dict[str, GroupApp] = {}
        for row in self.software.apps_in_group(organization_id=organization_id, group_id=group_id):
            app = apps.get(row.workload_key)
            if app is None:
                apps[row.workload_key] = GroupApp(**row._mapping, other_versions=0)
                continue
            app.devices += row.devices
            app.other_versions += row.devices
            app.pending += row.pending
            app.problems += row.problems
            app.stopped += row.stopped
            app.healthy += row.healthy
        return list(apps.values())

    def readable(
        self, *, actor: User, organization_id: uuid.UUID, device_id: uuid.UUID, software_id: uuid.UUID
    ) -> DeviceSoftware:
        """One workload of a device the user may read; 404 outside the organization or device."""
        membership = self.authz.require_membership(user_id=actor.id, organization_id=organization_id)
        device = self.devices.get(organization_id=organization_id, device_id=device_id)
        if device is None:
            raise NotFoundError("device_not_found", "Device was not found.")
        self.authz.require(membership, "device.read", device_group_id=device.device_group_id)
        row = self.session.get(DeviceSoftware, software_id)
        if row is None or row.device_id != device.id or row.organization_id != organization_id:
            raise NotFoundError("software_not_found", "This device has no such software.")
        return row

    def detail_for_operator(
        self, *, actor: User, organization_id: uuid.UUID, device_id: uuid.UUID, software_id: uuid.UUID
    ) -> DeviceSoftwareDetailResponse:
        from app.device_actions.models import WORKLOAD_KINDS
        from app.device_actions.service import advertised_actions

        row = self.readable(actor=actor, organization_id=organization_id, device_id=device_id, software_id=software_id)
        device = self.devices.get(organization_id=organization_id, device_id=device_id)
        membership = self.authz.require_membership(user_id=actor.id, organization_id=organization_id)
        return DeviceSoftwareDetailResponse(
            **self._to_response(row).model_dump(),
            snapshot=WorkloadSnapshot.model_validate(row.snapshot) if row.snapshot else None,
            snapshot_at=row.snapshot_at,
            supported_actions=sorted(WORKLOAD_KINDS.intersection(advertised_actions(device) or [])),
            can_manage=self.authz.check(membership, "software.manage", device_group_id=device.device_group_id),
        )

    def store_snapshot(self, *, organization_id: uuid.UUID, device_id: uuid.UUID, snapshot: WorkloadSnapshot) -> bool:
        """Keep a workload's latest snapshot. Unknown workloads are ignored."""
        row = self.software.get_by_workload(device_id=device_id, workload_key=snapshot.workload_key)
        if row is None or row.organization_id != organization_id:
            return False
        row.snapshot = snapshot.model_dump(mode="json")
        # The server's time: a device clock may be wrong.
        row.snapshot_at = datetime.now(UTC)
        self.session.commit()
        return True

    def _next_revision(self, row: DeviceSoftware) -> int:
        """The desired revision a write gives the row: newer than any revision the device has seen.

        The row is deleted when an uninstall is done, but the device keeps the revision that
        uninstall ended and ignores that revision and older ones of the workload. A new row would
        start again at 1, so it is counted on from the uninstall orders too (they are kept).
        """
        ended = self.session.scalar(
            select(func.max(DeviceAction.revision)).where(
                DeviceAction.device_id == row.device_id,
                DeviceAction.workload_key == row.workload_key,
                DeviceAction.kind == KIND_WORKLOAD_UNINSTALL,
            )
        )
        return max(int(row.desired_revision or 0), int(ended or 0)) + 1

    def set_desired_software(
        self,
        *,
        organization_id: uuid.UUID,
        device_id: uuid.UUID,
        deployment: Deployment,
        commit: bool = True,
    ) -> DeviceSoftware:
        """Point a device workload at a Deploy: its artifact version with its settings."""
        if deployment.organization_id != organization_id:
            raise NotFoundError("deployment_not_found", "Deployment was not found.")
        device = self.devices.get(organization_id=organization_id, device_id=device_id)
        if device is None:
            raise NotFoundError("device_not_found", "Device was not found.")

        workload_key = deployment.workload_key
        row = self.software.get_by_workload(device_id=device_id, workload_key=workload_key, for_update=True)
        if row is None:
            row = DeviceSoftware(
                organization_id=organization_id,
                device_id=device_id,
                workload_key=workload_key,
                kind=deployment.kind,
            )
            self.software.create(row)

        row.kind = deployment.kind
        row.desired_deployment_id = deployment.id
        row.desired_revision = self._next_revision(row)
        row.desired_spec = dict(deployment.spec)
        row.sync_status = SoftwareSyncStatus.PENDING.value
        row.progress_percent = 0
        row.phase = None
        row.last_error = None
        if commit:
            self.session.commit()
            self.session.refresh(row)
        else:
            self.session.flush()
        return row

    def clear_desired_software(
        self,
        *,
        organization_id: uuid.UUID,
        device_id: uuid.UUID,
        workload_key: str,
        commit: bool = True,
    ) -> DeviceSoftware | None:
        """Clear the desired Deploy of a workload (used when cancelling a Deploy)."""
        row = self.software.get_by_workload(device_id=device_id, workload_key=workload_key, for_update=True)
        if row is None or row.organization_id != organization_id:
            return None
        row.desired_deployment_id = None
        row.desired_revision = self._next_revision(row)
        row.desired_spec = {}
        row.sync_status = SoftwareSyncStatus.CANCELLED.value
        row.progress_percent = 0
        row.last_error = None
        if commit:
            self.session.commit()
            self.session.refresh(row)
        else:
            self.session.flush()
        return row

    def artifact_is_desired_for_device(
        self,
        *,
        organization_id: uuid.UUID,
        device_id: uuid.UUID,
        artifact_id: uuid.UUID,
    ) -> bool:
        """True when ``artifact_id`` is what an active desired Deploy installs on the device."""
        for row in self.software.list_for_device(device_id=device_id):
            if row.organization_id != organization_id:
                continue
            if row.sync_status == SoftwareSyncStatus.CANCELLED.value:
                continue
            found = self._deployed(organization_id, row.desired_deployment_id)
            if found is not None and found[1].id == artifact_id:
                return True
        return False

    def require_desired_artifact(
        self,
        *,
        organization_id: uuid.UUID,
        device_id: uuid.UUID,
        artifact_id: uuid.UUID,
    ) -> None:
        if not self.artifact_is_desired_for_device(
            organization_id=organization_id,
            device_id=device_id,
            artifact_id=artifact_id,
        ):
            raise NotFoundError("artifact_not_found", "Artifact was not found.")

    def list_desired_for_agent(self, *, device_id: uuid.UUID) -> list[DesiredSoftwareItem]:
        items: list[DesiredSoftwareItem] = []
        signing = SigningService(self.session)
        for row in self.software.list_for_device(device_id=device_id):
            if row.sync_status == SoftwareSyncStatus.CANCELLED.value:
                continue
            found = self._deployed(row.organization_id, row.desired_deployment_id)
            if found is None:
                continue
            deployment, artifact = found
            is_file = artifact.source == ArtifactSource.FILE
            artifact_sha256 = artifact.checksum_sha256.lower() if is_file and artifact.checksum_sha256 else None
            item = DesiredSoftwareItem(
                workload_key=row.workload_key,
                kind=row.kind,
                deployment_id=deployment.id,
                artifact_name=artifact.name,
                artifact_version=artifact.version,
                artifact_id=artifact.id if is_file else None,
                revision=row.desired_revision,
                spec=row.desired_spec,
                artifact_sha256=artifact_sha256,
            )
            item.key_id, item.signature = signing.sign_desired(
                row.organization_id, signed_desired_payload(device_id, item)
            )
            items.append(item)
        # The first call for an organization creates its signing key.
        self.session.commit()
        return items

    def apply_software_reports(
        self,
        *,
        organization_id: uuid.UUID,
        device_id: uuid.UUID,
        reports: list[SoftwareReportItem],
        commit: bool = True,
    ) -> None:
        """Apply agent reports. Unknown workloads are ignored."""
        # Before the workload rows, as cancel and the rollout do, so they cannot deadlock.
        self.session.execute(
            select(Deployment.id)
            .where(
                Deployment.organization_id == organization_id,
                Deployment.status.in_((DeploymentStatus.IN_PROGRESS.value, DeploymentStatus.PAUSED.value)),
                Deployment.id.in_(
                    select(DeploymentDevice.deployment_id).where(DeploymentDevice.device_id == device_id)
                ),
            )
            .order_by(Deployment.id)
            .with_for_update(key_share=True)
        )
        now = datetime.now(UTC)
        for report in reports:
            refusal = stale_refusal(report)
            # A catch-up writes the desired revision: serialize it with the other writers.
            row = self.software.get_by_workload(
                device_id=device_id, workload_key=report.workload_key, for_update=refusal is not None
            )
            if row is None or row.organization_id != organization_id:
                continue
            if refusal is not None and self._count_past_device(row, refusal, now):
                continue

            if report.installed_deployment_id is not None:
                found = self._deployed(organization_id, report.installed_deployment_id)
                if found is None:
                    continue
                row.installed_deployment_id = found[0].id
                row.installed_version = report.installed_version or found[1].version
            elif report.installed_version is not None:
                row.installed_version = report.installed_version

            row.health = report.health.value
            row.stopped_by_user = report.stopped_by_user
            row.reported_at = now
            # About a Deploy that was replaced while the agent installed it or rolled it back.
            replaced = report.revision is not None and report.revision < row.desired_revision
            if not replaced:
                if report.progress_percent is not None:
                    row.progress_percent = report.progress_percent
                if "last_error" in report.model_fields_set:
                    row.last_error = report.last_error
                # Progress reports of older agents carry no phase; a finished update clears it.
                if "phase" in report.model_fields_set:
                    row.phase = report.phase
                elif report.sync_status not in (None, SoftwareSyncStatus.UPDATING, SoftwareSyncStatus.PENDING):
                    row.phase = None

            if replaced:
                pass  # the deploy keeps the status it has
            elif row.sync_status == SoftwareSyncStatus.UNINSTALLING.value and row.desired_deployment_id is None:
                pass  # an uninstall order is out: only its own report ends it (uninstall_reported)
            elif (
                report.sync_status == SoftwareSyncStatus.IN_SYNC
                and report.installed_deployment_id is not None
                and row.desired_deployment_id is not None
                and report.installed_deployment_id != row.desired_deployment_id
            ):
                # The same, from an agent that does not report the revision.
                row.sync_status = SoftwareSyncStatus.UPDATING.value
            elif report.sync_status is not None:
                row.sync_status = report.sync_status.value
            elif (
                row.desired_deployment_id is not None
                and row.installed_deployment_id == row.desired_deployment_id
                and row.health == SoftwareHealth.HEALTHY.value
            ):
                row.sync_status = SoftwareSyncStatus.IN_SYNC.value
                row.progress_percent = 100
                row.last_error = None
            elif row.health == SoftwareHealth.UNHEALTHY.value:
                row.sync_status = SoftwareSyncStatus.FAILED.value

            self._sync_deployment_progress(
                organization_id=organization_id,
                device_id=device_id,
                workload_key=row.workload_key,
            )
            self._sync_endpoint_availability(
                organization_id=organization_id,
                device_id=device_id,
                workload_key=row.workload_key,
            )

        if commit:
            self.session.commit()
        else:
            self.session.flush()

    def _count_past_device(self, row: DeviceSoftware, refusal: tuple[int | None, int], now: datetime) -> bool:
        """Move the Deploy past a revision the device already applied; True when it did.

        The device refuses a desired revision older than the one it applied (a replayed signed
        order). The server's count can be behind the device's: the device was removed and
        enrolled again, or the database was restored. The device says which revision it has; the
        Deploy gets the next one, is signed again with it, and the device installs it. Only a
        Deploy that is still wanted moves, and only for a report about its current revision.
        """
        refused, ahead = refusal
        current = int(row.desired_revision or 0)
        if row.desired_deployment_id is None or ahead < current or (refused is not None and refused != current):
            return False
        row.desired_revision = ahead + 1
        row.sync_status = SoftwareSyncStatus.PENDING.value
        row.progress_percent = 0
        row.last_error = None
        row.reported_at = now
        deploy_row = self.session.scalar(
            select(DeploymentDevice).where(
                DeploymentDevice.deployment_id == row.desired_deployment_id,
                DeploymentDevice.device_id == row.device_id,
            )
        )
        if deploy_row is not None and deploy_row.desired_revision == current:
            # Cancel compares it with the row's: the Deploy still owns the write.
            deploy_row.desired_revision = row.desired_revision
        return True

    def _sync_deployment_progress(
        self,
        *,
        organization_id: uuid.UUID,
        device_id: uuid.UUID,
        workload_key: str,
    ) -> None:
        """Best-effort: advance open Deploy rows when agents report software status."""
        from app.deployments.service import DeploymentService

        DeploymentService(self.session).sync_progress_from_software(
            organization_id=organization_id,
            device_id=device_id,
            workload_key=workload_key,
        )

    def _sync_endpoint_availability(
        self,
        *,
        organization_id: uuid.UUID,
        device_id: uuid.UUID,
        workload_key: str,
    ) -> None:
        from app.endpoints.service import EndpointService

        EndpointService(self.session).sync_from_software(
            organization_id=organization_id,
            device_id=device_id,
            workload_key=workload_key,
        )

    def apply_capabilities(self, *, device_id: uuid.UUID, capabilities: dict[str, Any]) -> None:
        """Store agent-reported capabilities (and module health) on the device metadata.

        The latest report replaces the previous one; ``capabilities_reported_at`` says when
        it arrived, so the console can tell stale module health from current.
        """
        from sqlalchemy.orm.attributes import flag_modified

        from app.devices.capabilities import normalize_capabilities

        device = self.session.get(Device, device_id)
        if device is None:
            return
        meta = dict(device.metadata_ or {})
        meta["capabilities"] = normalize_capabilities(capabilities)
        meta["capabilities_reported_at"] = datetime.now(UTC).isoformat()
        device.metadata_ = meta
        # JSONB: force dirty so a heartbeat that only flips booleans always persists.
        flag_modified(device, "metadata_")
