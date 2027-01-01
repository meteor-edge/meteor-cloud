"""What a device group should have, next to what its devices have."""

from __future__ import annotations

import uuid
from collections import defaultdict
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.artifacts.kinds import host_needs, refuse_removed_kind
from app.artifacts.models import Artifact
from app.audit.service import AuditRecorder
from app.authorization.service import AuthzService
from app.core.exceptions import AppError, NotFoundError, ValidationAppError
from app.deployments import group_apps
from app.deployments.group_app_models import DeviceGroupApp
from app.deployments.kinds import WorkloadKind
from app.deployments.models import Deployment, DeploymentDevice, DeploymentDeviceStatus
from app.deployments.schemas import DeploymentCreate, DeployTarget
from app.deployments.service import DeploymentService
from app.deployments.software_models import DeviceSoftware, SoftwareSyncStatus
from app.deployments.software_repository import DeviceSoftwareRepository
from app.deployments.software_schemas import (
    DeviceGroupApps,
    DeviceGroupAppStatus,
    GroupApp,
    GroupAppDevice,
    GroupAppInstallResponse,
    GroupAppState,
)
from app.devices.models import Device, DeviceGroup
from app.devices.repository import DeviceGroupRepository, DeviceRepository
from app.identity.models import User
from app.registry.images import RegistryImages


class GroupAppService:
    def __init__(self, session: Session, deployments: DeploymentService) -> None:
        self.session = session
        self.deployments = deployments
        self.software = DeviceSoftwareRepository(session)
        self.authz = AuthzService(session)
        self.audit = AuditRecorder(session)

    def _group(self, actor: User, organization_id: uuid.UUID, group_id: uuid.UUID, permission: str) -> DeviceGroup:
        membership = self.authz.require_membership(user_id=actor.id, organization_id=organization_id)
        self.authz.require(membership, permission, device_group_id=group_id)
        if permission != "device.read":
            # "deployment" permissions carry no group scope of their own.
            self.authz.require(membership, "device.read", device_group_id=group_id)
        group = DeviceGroupRepository(self.session).get(organization_id=organization_id, group_id=group_id)
        if group is None:
            raise NotFoundError("device_group_not_found", "Device group was not found.")
        return group

    def _saved(self, group_id: uuid.UUID) -> list[tuple[DeviceGroupApp, Deployment, Artifact]]:
        rows = self.session.execute(
            select(DeviceGroupApp, Deployment, Artifact)
            .join(Deployment, Deployment.id == DeviceGroupApp.deployment_id)
            .join(Artifact, Artifact.id == Deployment.artifact_id)
            .where(DeviceGroupApp.device_group_id == group_id)
            .order_by(DeviceGroupApp.workload_key)
        ).all()
        return [(row, deployment, artifact) for row, deployment, artifact in rows]

    def _one(self, group: DeviceGroup, workload_key: str) -> tuple[DeviceGroupApp, Deployment, Artifact]:
        for found in self._saved(group.id):
            if found[0].workload_key == workload_key:
                return found
        raise NotFoundError("group_app_not_found", "This app is not on the group's list.")

    def list_for_group(self, *, actor: User, organization_id: uuid.UUID, group_id: uuid.UUID) -> list[GroupApp]:
        """The apps on the group's list, then those that only some of its devices have; by name."""
        self._group(actor, organization_id, group_id, "device.read")
        saved = {row.workload_key: (deployment, artifact) for row, deployment, artifact in self._saved(group_id)}
        apps: dict[str, GroupApp] = {}
        for key, (deployment, artifact) in saved.items():
            apps[key] = GroupApp(
                workload_key=key,
                kind=deployment.kind,
                deployment_id=deployment.id,
                artifact_id=artifact.id,
                name=artifact.name,
                version=artifact.version,
                hub_app=artifact.hub_app,
                deployed_at=deployment.created_at,
                devices=0,
                other_versions=0,
                pending=0,
                problems=0,
                stopped=0,
                healthy=0,
                saved=True,
            )
        matched: set[str] = set()
        for row in self.software.apps_in_group(organization_id=organization_id, group_id=group_id):
            key = row.workload_key
            other = self.session.get(Artifact, row.artifact_id)
            if key not in apps:
                hub_app = other.hub_app if other else None
                apps[key] = GroupApp(**row._mapping, other_versions=0, hub_app=hub_app)
                continue
            app = apps[key]
            if app.saved and other is not None and group_apps.same_version(saved[key][1], other):
                if key not in matched:
                    # The newest Deploy of the version the group asks for.
                    matched.add(key)
                    app.deployment_id, app.artifact_id = row.deployment_id, row.artifact_id
                    app.deployed_at = row.deployed_at
            else:
                app.other_versions += row.devices
            app.devices += row.devices
            app.pending += row.pending
            app.problems += row.problems
            app.stopped += row.stopped
            app.healthy += row.healthy
        for key, devices in self._without(group_id, saved).items():
            variants = group_apps.variants(self.session, saved[key][1])
            apps[key].missing = sum(
                group_apps.variant_for(variants, device.device_type_id) is not None for device in devices
            )
        return sorted(apps.values(), key=lambda app: (not app.saved, app.workload_key))

    def _without(
        self, group_id: uuid.UUID, saved: dict[str, tuple[Deployment, Artifact]]
    ) -> dict[str, list[Device]]:
        """Per app, the group's enabled devices that do not have it and are not about to get it."""
        if not saved:
            return {}
        devices = self.session.scalars(
            select(Device)
            .where(Device.device_group_id == group_id, Device.is_enabled.is_(True))
            .order_by(func.lower(Device.name), Device.id)
        ).all()
        has: dict[str, set[uuid.UUID]] = defaultdict(set)
        for key, device_id in self.session.execute(
            select(DeviceSoftware.workload_key, DeviceSoftware.device_id)
            .join(Device, Device.id == DeviceSoftware.device_id)
            .where(
                Device.device_group_id == group_id,
                DeviceSoftware.workload_key.in_(list(saved)),
                group_apps.has_app(),
            )
        ):
            has[key].add(device_id)
        for key, (deployment, _) in saved.items():
            has[key] |= self._queued(deployment)
        return {key: [device for device in devices if device.id not in has[key]] for key in saved}

    def _queued(self, deployment: Deployment, device_id: uuid.UUID | None = None) -> set[uuid.UUID]:
        statement = select(DeploymentDevice.device_id).where(
            DeploymentDevice.deployment_id == deployment.id,
            DeploymentDevice.status == DeploymentDeviceStatus.QUEUED.value,
        )
        if device_id is not None:
            statement = statement.where(DeploymentDevice.device_id == device_id)
        return set(self.session.scalars(statement))

    def _platforms(self, deployment: Deployment) -> dict[str, list[dict[str, Any]]]:
        """What the app's images are built for. May ask the registry: once for all devices."""
        return RegistryImages(self.session).platforms(deployment.organization_id, dict(deployment.spec or {}))

    def _reason(
        self,
        device: Device,
        deployment: Deployment,
        artifact: Artifact,
        variants: list[Artifact],
        platforms: dict[str, list[dict[str, Any]]],
    ) -> str | None:
        """Why the app cannot be installed on the device. MeteorHub's install form checks its own apps."""
        if artifact.hub_app is not None:
            return None
        build = group_apps.variant_for(variants, device.device_type_id)
        if build is None:
            return self.deployments._device_type_mismatch(device, artifact)
        spec = dict(deployment.spec or {})
        uses_device = host_needs(
            deployment.kind, build.spec if deployment.kind == WorkloadKind.DOCKER_COMPOSE.value else spec
        )
        return (
            self.deployments.unsupported_reason(device, deployment.kind)
            or self.deployments.missing_feature(device, spec)
            or (self.deployments._host_access_mismatch(device, uses_device) if uses_device else None)
            or (RegistryImages.platform_mismatch(platforms, device) if build.id == artifact.id else None)
        )

    def list_for_device(
        self, *, actor: User, organization_id: uuid.UUID, device_id: uuid.UUID
    ) -> DeviceGroupApps | None:
        """What the device's group should have, and whether this device has it; None without a group."""
        membership = self.authz.require_membership(user_id=actor.id, organization_id=organization_id)
        device = DeviceRepository(self.session).get(organization_id=organization_id, device_id=device_id)
        if device is None:
            raise NotFoundError("device_not_found", "Device was not found.")
        self.authz.require(membership, "device.read", device_group_id=device.device_group_id)
        if device.device_group_id is None:
            return None
        group = self.session.get_one(DeviceGroup, device.device_group_id)
        software = {row.workload_key: row for row in self.software.list_for_device(device_id=device.id)}
        apps = []
        for row, deployment, artifact in self._saved(group.id):
            reason = None
            state = self._state(software.get(row.workload_key), artifact)
            if state != GroupAppState.INSTALLED:
                if self._queued(deployment, device.id):
                    state = GroupAppState.QUEUED
                else:
                    reason = self._reason(
                        device,
                        deployment,
                        artifact,
                        group_apps.variants(self.session, artifact),
                        self._platforms(deployment),
                    )
            apps.append(
                DeviceGroupAppStatus(
                    workload_key=row.workload_key,
                    kind=deployment.kind,
                    deployment_id=deployment.id,
                    name=artifact.name,
                    version=artifact.version,
                    hub_app=artifact.hub_app,
                    state=state,
                    reason=reason,
                )
            )
        return DeviceGroupApps(group_id=group.id, group_name=group.name, apps=apps)

    def _state(self, row: DeviceSoftware | None, wanted: Artifact) -> GroupAppState:
        if row is None or row.sync_status == SoftwareSyncStatus.UNINSTALLING.value:
            return GroupAppState.MISSING
        current = row.desired_deployment_id or row.installed_deployment_id
        if row.sync_status in {SoftwareSyncStatus.FAILED.value, SoftwareSyncStatus.ROLLED_BACK.value}:
            # After a failed update the device still runs what it had.
            if current is not None and row.installed_deployment_id is None:
                return GroupAppState.FAILED
            current = row.installed_deployment_id
        if current is None:
            return GroupAppState.MISSING
        deployment = self.session.get(Deployment, current)
        other = self.session.get(Artifact, deployment.artifact_id) if deployment is not None else None
        if other is not None and not group_apps.same_version(wanted, other):
            return GroupAppState.OTHER_VERSION
        return GroupAppState.INSTALLED

    def devices_without(
        self, *, actor: User, organization_id: uuid.UUID, group_id: uuid.UUID, workload_key: str
    ) -> list[GroupAppDevice]:
        """The group's devices that do not have the app, and why one cannot get it."""
        group = self._group(actor, organization_id, group_id, "device.read")
        _, deployment, artifact = self._one(group, workload_key)
        variants = group_apps.variants(self.session, artifact)
        platforms = self._platforms(deployment)
        return [
            GroupAppDevice(
                device_id=device.id,
                device_name=device.name,
                reason=self._reason(device, deployment, artifact, variants, platforms),
            )
            for device in self._without(group.id, {workload_key: (deployment, artifact)})[workload_key]
        ]

    def add(
        self, *, actor: User, organization_id: uuid.UUID, group_id: uuid.UUID, deployment_id: uuid.UUID
    ) -> list[GroupApp]:
        """Put the app of a Deploy that a device of the group got on the group's list."""
        group = self._group(actor, organization_id, group_id, "deployment.create")
        deployment = self.session.scalar(
            select(Deployment)
            .join(DeploymentDevice, DeploymentDevice.deployment_id == Deployment.id)
            .join(Device, Device.id == DeploymentDevice.device_id)
            .where(
                Deployment.id == deployment_id,
                Deployment.organization_id == organization_id,
                Device.device_group_id == group.id,
            )
            .limit(1)
        )
        if deployment is None:
            raise NotFoundError("deployment_not_found", "No device of this group got that deployment.")
        if deployment.kind == WorkloadKind.OS_UPDATE.value:
            raise ValidationAppError("group_app_os_update", "An OS update cannot be on a group's list of apps.")
        artifact = self.session.get_one(Artifact, deployment.artifact_id)
        refuse_removed_kind(artifact.kind)
        group_apps.save(self.session, deployment=deployment, group_ids=[group.id], user_id=actor.id)
        self._record(actor, group, "device_group.app_add", deployment.workload_key, version=artifact.version)
        self.session.commit()
        return self.list_for_group(actor=actor, organization_id=organization_id, group_id=group.id)

    def remove(
        self, *, actor: User, organization_id: uuid.UUID, group_id: uuid.UUID, workload_key: str
    ) -> None:
        """Take an app off the list. The devices keep it."""
        group = self._group(actor, organization_id, group_id, "deployment.create")
        row, _, artifact = self._one(group, workload_key)
        self.session.delete(row)
        self._record(actor, group, "device_group.app_remove", workload_key, version=artifact.version)
        self.session.commit()

    def install(
        self,
        *,
        actor: User,
        organization_id: uuid.UUID,
        group_id: uuid.UUID,
        workload_key: str,
        device_ids: list[uuid.UUID],
    ) -> GroupAppInstallResponse:
        """Deploy the group's version, with the settings and secrets it has there, to these devices of the group."""
        group = self._group(actor, organization_id, group_id, "deployment.create")
        _, source, artifact = self._one(group, workload_key)
        if artifact.hub_app is not None:
            raise ValidationAppError(
                "install_from_hub", f"{artifact.name} is a MeteorHub app. Install it from MeteorHub."
            )
        # Plain values: each Deploy below commits.
        source_id, own_build, name = source.id, artifact.id, f"{artifact.name} from {group.name}"
        # The container or project name can be another one in another build: it stays the same app.
        named = "container_name" if source.kind == WorkloadKind.DOCKER.value else "project_name"
        overrides = {**(source.overrides or {}), named: workload_key}
        devices = self.session.scalars(
            select(Device)
            .where(Device.device_group_id == group.id, Device.id.in_(device_ids), Device.is_enabled.is_(True))
            .order_by(func.lower(Device.name), Device.id)
        ).all()
        if len(devices) != len(set(device_ids)):
            raise ValidationAppError(
                "group_devices_changed", "Some of these devices are no longer in the group or are disabled. Try again."
            )
        variants = group_apps.variants(self.session, artifact)
        builds: dict[uuid.UUID, list[uuid.UUID]] = defaultdict(list)
        skipped: list[GroupAppDevice] = []
        names = {device.id: device.name for device in devices}
        for device in devices:
            build = group_apps.variant_for(variants, device.device_type_id)
            if build is None:
                reason = self.deployments._device_type_mismatch(device, artifact)
                skipped.append(GroupAppDevice(device_id=device.id, device_name=device.name, reason=reason))
            else:
                builds[build.id].append(device.id)
        if not builds:
            raise ValidationAppError("device_type_mismatch", skipped[0].reason or "No device can run this app.")
        created: list[uuid.UUID] = []
        for position, (artifact_id, ids) in enumerate(builds.items()):
            try:
                deployment = self.deployments.create_deployment(
                    actor=actor,
                    organization_id=organization_id,
                    payload=DeploymentCreate(
                        artifact_id=artifact_id,
                        target=DeployTarget(device_ids=ids),
                        name=name[:255],
                        overrides=overrides,
                        secrets_from_deployment_id=source_id,
                    ),
                    # Exactly what the group got, also when the app's defaults changed since.
                    restore=self.session.get(Deployment, source_id) if artifact_id == own_build else None,
                )
            except AppError as exc:
                self.session.rollback()
                if not created and position == len(builds) - 1:
                    raise
                skipped += [
                    GroupAppDevice(device_id=item, device_name=names[item], reason=exc.message) for item in ids
                ]
                continue
            created.append(deployment.id)
            skipped += [
                GroupAppDevice(
                    device_id=row.device_id, device_name=names[row.device_id], reason=row.last_error or "Skipped."
                )
                for row in deployment.devices or []
                if row.status == DeploymentDeviceStatus.SKIPPED.value
            ]
        self._record(
            actor,
            self.session.get_one(DeviceGroup, group_id),
            "device_group.app_install",
            workload_key,
            deployment_ids=[str(value) for value in created],
            device_count=len(devices) - len(skipped),
        )
        self.session.commit()
        return GroupAppInstallResponse(deployment_ids=created, skipped=skipped)

    def _record(self, actor: User, group: DeviceGroup, action: str, workload_key: str, **metadata: object) -> None:
        self.audit.record(
            actor=actor,
            organization_id=group.organization_id,
            action=action,
            resource_type="device_group",
            resource_id=group.id,
            metadata={"name": group.name, "app": workload_key, **metadata},
        )
