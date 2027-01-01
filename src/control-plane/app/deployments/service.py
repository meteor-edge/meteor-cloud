"""Deploy action: targeting, history, cancel, progressive rollout, retry, rollback."""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from app.adapters import deployment_provider as resolve_deployment_provider
from app.applications.models import Application
from app.applications.service import (
    ApplicationService,
    application_slug_from_spec,
    application_unavailable,
    default_application_slug,
)
from app.artifacts.kinds import host_access_problem, host_needs, refuse_removed_kind, stack_host_access
from app.artifacts.models import HUB_SLUG, Artifact
from app.artifacts.repository import ArtifactRepository
from app.audit.service import AuditRecorder
from app.authorization.service import AuthzService
from app.core.config import get_settings
from app.core.config import get_settings as _settings
from app.core.exceptions import AppError, ConflictError, NotFoundError, ValidationAppError
from app.core.metrics import (
    DEPLOYMENT_DEVICE_RESULTS,
    DEPLOYMENTS_CREATED,
    DEPLOYMENTS_FINISHED,
    inc_after_commit,
)
from app.deployments import group_apps, uninstall
from app.deployments.install import (
    Install,
    effective_spec,
    install_of,
    own_settings,
    with_new_variables,
    workload_kind,
)
from app.deployments.kinds import WorkloadKind, docker_host_ports, version_tuple
from app.deployments.models import (
    Deployment,
    DeploymentDevice,
    DeploymentDeviceStatus,
    DeploymentStatus,
)
from app.deployments.repository import DeploymentRepository
from app.deployments.rollout import (
    PAUSE_MANUAL,
    RolloutConfig,
    RolloutRow,
    config_from_rollout,
    plan_tick,
)
from app.deployments.schemas import (
    ArtifactBrief,
    DeployedVersion,
    DeploymentCounts,
    DeploymentCreate,
    DeploymentDeviceResponse,
    DeploymentPreview,
    DeploymentResponse,
    DeployRollout,
    DeployTarget,
    EndpointSpec,
    PreviewCounts,
    PreviewDevice,
    PreviousVersion,
    RollbackFailedGroup,
    RollbackPreview,
    RollbackPreviewGroup,
    RollbackResponse,
    RollbackSkippedDevice,
    UninstallPreview,
    UninstallResponse,
)
from app.deployments.secrets import DeploymentSecrets
from app.deployments.software_models import DeviceSoftware, SoftwareHealth, SoftwareSyncStatus
from app.deployments.software_repository import DeviceSoftwareRepository
from app.deployments.software_service import DeviceSoftwareService
from app.deployments.uninstall import uninstall_states
from app.devices.models import Device, DeviceGroup, DeviceType
from app.devices.repository import DeviceRepository
from app.devices.schemas import Page
from app.endpoints.models import ApplicationEndpoint
from app.endpoints.repository import EndpointRepository
from app.identity.models import User
from app.ports.deployment import DeploymentProvider
from app.registry.images import RegistryImages
from app.tenancy.models import OrganizationMembership

logger = logging.getLogger(__name__)

_NO_PREVIOUS_REASON = (
    "No earlier working version: this Deploy was its first install (or the ones before it failed), "
    "so it was left as is. Uninstall removes it."
)
_OPEN_RESULTS = frozenset({DeploymentDeviceStatus.PENDING.value, DeploymentDeviceStatus.UPDATING.value})
_MOVED_ON_REASON = "It got another deployment of this software since, or this one was uninstalled from it."
# How many earlier Deploys of one device a rollback looks through for one that worked.
_ROLLBACK_HISTORY_DEPTH = 20
# Results of an earlier Deploy on a device that mean it is not a version to go back to.
_NOT_INSTALLED_RESULTS = frozenset(
    {
        DeploymentDeviceStatus.FAILED.value,
        DeploymentDeviceStatus.CANCELLED.value,
        DeploymentDeviceStatus.TIMED_OUT.value,
        DeploymentDeviceStatus.SKIPPED.value,
    }
)
_NO_PREVIOUS_OS_REASON = (
    "No earlier OS update: the device ran the OS it was flashed with, and that OS had not been "
    "deployed when this Deploy started. Upload that image's .mender as an os_update (same "
    "artifact_name) and deploy it to go back."
)


def _no_previous_reason(deployment: Deployment) -> str:
    return _NO_PREVIOUS_OS_REASON if deployment.kind == "os_update" else _NO_PREVIOUS_REASON


_KIND_LABELS = {
    WorkloadKind.SYSTEMD.value: "systemd service",
    WorkloadKind.DOCKER.value: "Single container",
    WorkloadKind.DOCKER_COMPOSE.value: "Compose application",
    WorkloadKind.OS_UPDATE.value: "OS update",
}


@dataclass
class _DeviceOutcome:
    """What a Deploy does on one target device."""

    device: Device
    # The device's desired Deploy for the workload before this one (a rollback goes back to it).
    previous_desired: uuid.UUID | None
    current: Deployment | None
    install: bool
    reason: str | None
    # Skipped because it already runs this version with these settings (it can still be published).
    installed: bool = False


@dataclass(frozen=True)
class SettingsInUse:
    """The Deploy a device runs an artifact from, and what it set on top of the artifact's defaults."""

    device_id: uuid.UUID
    deployment: Deployment
    label: str
    overrides: dict[str, Any]
    secrets: dict[str, str] = field(repr=False)


@dataclass
class _DeployPlan:
    artifact: Artifact
    kind: WorkloadKind
    spec: dict[str, Any]
    overrides: dict[str, Any]
    secrets: dict[str, str]
    install: Install
    devices: list[Device]
    outcomes: list[_DeviceOutcome]
    # The public address each published device gets (empty when the Deploy publishes nothing).
    endpoint_hostnames: dict[uuid.UUID, str]


def _kind_value(kind: Any) -> str:
    return kind.value if hasattr(kind, "value") else str(kind)


_CANCELLABLE_STATUSES = frozenset({DeploymentStatus.IN_PROGRESS.value, DeploymentStatus.PAUSED.value})

# Device outcomes counted when an agent report moves a row into them.
_REPORTED_DEVICE_RESULTS = frozenset(
    {
        DeploymentDeviceStatus.SUCCEEDED.value,
        DeploymentDeviceStatus.FAILED.value,
        DeploymentDeviceStatus.CANCELLED.value,
    }
)

# Capability flag required for each workload kind (when the device has reported caps).
_KIND_CAPABILITY: dict[str, str] = {
    WorkloadKind.SYSTEMD.value: "systemd",
    WorkloadKind.DOCKER.value: "docker",
    WorkloadKind.DOCKER_COMPOSE.value: "docker_compose",
}


ALREADY_INSTALLED_REASON = "Already installed and healthy. Use force to reinstall."


def _already_installed(
    software: DeviceSoftware | None, current: Deployment | None, artifact_id: uuid.UUID, spec: dict[str, Any]
) -> bool:
    """Whether a new Deploy would only reinstall what the device runs: the same artifact version
    with the same settings, installed and healthy. Unhealthy or failed devices are not skipped,
    because a reinstall may repair them. ``current`` is the device's desired Deploy.
    """
    return (
        software is not None
        and current is not None
        and current.artifact_id == artifact_id
        and software.installed_deployment_id == software.desired_deployment_id
        and software.sync_status == SoftwareSyncStatus.IN_SYNC.value
        and software.health == SoftwareHealth.HEALTHY.value
        and software.desired_spec == spec
    )


class DeploymentService:
    def __init__(
        self,
        session: Session,
        *,
        provider: DeploymentProvider | None = None,
        provider_name: str | None = None,
        resolve_provider: bool = True,
    ) -> None:
        self.session = session
        self.deployments = DeploymentRepository(session)
        self.devices = DeviceRepository(session)
        self.artifacts = ArtifactRepository(session)
        self.software = DeviceSoftwareService(session)
        self.software_rows = DeviceSoftwareRepository(session)
        self.authz = AuthzService(session)
        self.audit = AuditRecorder(session)
        self._provider = provider
        self._provider_name = provider_name or get_settings().deployment_provider
        # When False, ``provider=None`` means deployments are disabled (DI path).
        self._resolve_provider = resolve_provider

    def _provider_or_404(self) -> DeploymentProvider:
        if not self._resolve_provider:
            if self._provider is None:
                raise NotFoundError(
                    "deployments_disabled",
                    "Deployments are disabled for this deployment.",
                )
            return self._provider
        if self._provider is not None:
            return self._provider
        provider = resolve_deployment_provider(get_settings(), self.session)
        if provider is None:
            raise NotFoundError(
                "deployments_disabled",
                "Deployments are disabled for this deployment.",
            )
        return provider

    def _require_membership(self, organization_id: uuid.UUID, user_id: uuid.UUID) -> OrganizationMembership:
        return self.authz.require_membership(user_id=user_id, organization_id=organization_id)

    def _require_artifact(self, organization_id: uuid.UUID, artifact_id: uuid.UUID) -> Artifact:
        artifact = self.artifacts.get(organization_id=organization_id, artifact_id=artifact_id)
        if artifact is None:
            raise NotFoundError("artifact_not_found", "Artifact was not found.")
        return artifact

    @staticmethod
    def _install(deployment: Deployment, artifact: Artifact | None) -> Install:
        label = f"{artifact.name} {artifact.version}" if artifact is not None else deployment.workload_key
        return Install(
            kind=WorkloadKind(deployment.kind),
            spec=dict(deployment.spec or {}),
            workload_key=deployment.workload_key,
            label=label,
            app_name=deployment.workload_key,
        )

    def _require_deployment(self, organization_id: uuid.UUID, deployment_id: uuid.UUID) -> Deployment:
        deployment = self.deployments.get(organization_id=organization_id, deployment_id=deployment_id)
        if deployment is None:
            raise NotFoundError("deployment_not_found", "Deployment was not found.")
        return deployment

    def _rolled_back(self, deployment: Deployment) -> bool:
        return (
            self.session.scalar(
                select(Deployment.id).where(Deployment.rollback_of_deployment_id == deployment.id).limit(1)
            )
            is not None
        )

    def _has_previous(self, deployment: Deployment) -> bool:
        """Whether a device that received this Deploy had an earlier, working Deploy.

        Also when it got a later one since: false means that the first install is all there was.
        """
        return any(target is not None for target in self._rollback_targets(deployment).values())

    def _require_not_rolled_back(self, deployment: Deployment) -> None:
        """Resume/retry would write this Deploy again onto devices a rollback restored."""
        if self._rolled_back(deployment):
            raise ConflictError(
                "deployment_rolled_back",
                "This deployment was rolled back; create a new deployment instead.",
            )
        if deployment.uninstalled_at is not None:
            raise ConflictError(
                "deployment_uninstalled",
                "This deployment was uninstalled; create a new deployment instead.",
            )

    def device_supports_kind(self, device: Device, kind: WorkloadKind | str) -> bool:
        """False only when the device has reported capabilities and cannot install the kind."""
        return self.unsupported_reason(device, kind) is None

    def unsupported_reason(self, device: Device, kind: WorkloadKind | str) -> str | None:
        """Why the device cannot install workloads of ``kind``, or None when it can (or never said).

        Its agent lists ``deploy_kinds`` without this kind (the agent's code cannot install
        it), or it reports the kind's runtime as missing (``docker: false``).
        """
        kind_value = kind.value if isinstance(kind, WorkloadKind) else str(kind)
        caps = (device.metadata_ or {}).get("capabilities")
        if not isinstance(caps, dict) or not caps:
            return None
        deploy_kinds = caps.get("deploy_kinds")
        if isinstance(deploy_kinds, list) and kind_value not in deploy_kinds:
            return f"The device's agent cannot install {kind_value} workloads."
        required = _KIND_CAPABILITY.get(kind_value)
        if required is None or required not in caps or caps.get(required):
            return None
        return f"Device lacks {required} capability."

    def _host_access_mismatch(self, device: Device, needs: list[tuple[str, str]]) -> str | None:
        """Why a stack or app that uses the device itself may not run on it (its device type's host access)."""
        device_type = self.session.get(DeviceType, device.device_type_id) if device.device_type_id else None
        if device_type is None:
            return (
                f"{device.name} has no device type, so nothing may use the device itself (devices, host "
                "paths, host network or privileged mode). Give it a device type that allows it."
            )
        problem = host_access_problem(needs, stack_host_access(device_type.capabilities), device_type.name)
        return f"{problem} Allow it in the device type's host access settings." if problem else None

    def _device_type_mismatch(self, device: Device, artifact: Artifact) -> str | None:
        """Why the artifact is not for this device's type, or None. Without types it is for any device."""
        if not artifact.device_types or device.device_type_id in artifact.device_type_ids:
            return None
        meant_for = ", ".join(sorted(item.name for item in artifact.device_types))
        own = self.session.get(DeviceType, device.device_type_id) if device.device_type_id else None
        actual = f"is a {own.name}" if own is not None else "has no device type"
        return f"{device.name} {actual}; {artifact.name} {artifact.version} is for {meant_for}."

    @staticmethod
    def os_mismatch(device: Device, spec: dict[str, Any]) -> str | None:
        """Why the device cannot take this OS update, or None.

        Strict, unlike app kinds: a device that never said it runs an A/B image is skipped,
        because installing a root filesystem on the wrong device can leave it unbootable.
        """
        caps = (device.metadata_ or {}).get("capabilities")
        os_caps = caps.get("os") if isinstance(caps, dict) else None
        if not isinstance(os_caps, dict) or not os_caps.get("engine"):
            return f"{device.name} does not run an A/B OS image; reflash it with one to receive OS updates."
        engine = spec.get("engine", "mender")
        if os_caps.get("engine") != engine:
            return f"{device.name} runs the {os_caps.get('engine')} OS engine; this update is for {engine}."
        types = spec.get("compatible_device_types") or []
        if types and os_caps.get("device_type") not in types:
            board = os_caps.get("device_type") or "unknown board"
            return f"{device.name} is a {board}; this OS is for {', '.join(types)}."
        needed = version_tuple(spec.get("min_agent_version"))
        have = version_tuple(device.agent_version)
        if needed is not None and (have is None or have < needed):
            return f"The agent on {device.name} is too old for this OS update (needs {spec['min_agent_version']})."
        if os_caps.get("phase") in {"installing", "rebooting", "verifying", "rolling_back"}:
            return f"{device.name} is in the middle of another OS update."
        return None

    @staticmethod
    def missing_feature(device: Device, spec: dict[str, Any]) -> str | None:
        """Why the device's agent would ignore a setting of the Deploy, or None.

        None also when the agent never said what it supports, except for a systemd bundle.
        """
        caps = (device.metadata_ or {}).get("capabilities")
        bundle = bool(spec.get("unit_name") and spec.get("files"))
        local_bus = bool(spec.get("project_name") and spec.get("local_bus"))
        if not isinstance(caps, dict) or not isinstance(caps.get("deploy_kinds"), list):
            # Nothing reported: assume it can, except a systemd bundle, which an agent that does
            # not say so would install as the unit file, and the local network, which it lacks.
            if bundle:
                return (
                    f"The agent on {device.name} has not reported what it supports, so it may be too old for a "
                    "systemd bundle. Update meteorcli on the device."
                )
            if local_bus:
                return (
                    f"The agent on {device.name} has not reported what it supports, so it may be too old for "
                    "MeteorHub apps (the local network). Update meteorcli on the device."
                )
            return None
        needed = set()
        if spec.get("registry"):
            needed.add("registry")
        if spec.get("registry_images"):
            needed.add("compose_registry")
        if spec.get("project_name") and spec.get("secret_env"):
            needed.add("compose_secrets")
        elif any(spec.get(key) for key in ("volumes", "resources", "secret_env")):
            needed.add("run_options")
        if bundle:
            # An older agent would install the bundle's zip as the unit file.
            needed.add("systemd_bundle")
        if local_bus:
            # An older agent would run compose up without the network, which fails.
            needed.add("local_bus")
        if not spec.get("project_name") and any(spec.get(key) for key in ("devices", "binds", "privileged")):
            # An older agent would start the container without them.
            needed.add("host_access")
        if needed - set(caps.get("deploy_features") or []):
            return f"The agent on {device.name} is too old for these settings. Update meteorcli on the device."
        return None

    def expand_targets(
        self,
        *,
        membership: OrganizationMembership,
        organization_id: uuid.UUID,
        device_ids: list[uuid.UUID],
        group_ids: list[uuid.UUID],
        device_type_ids: list[uuid.UUID],
    ) -> list[Device]:
        """Resolve target selectors to enabled, in-scope devices (deduped)."""
        collected: dict[uuid.UUID, Device] = {}

        for device_id in device_ids:
            device = self.devices.get(organization_id=organization_id, device_id=device_id)
            if device is None:
                raise NotFoundError("device_not_found", f"Device {device_id} was not found.")
            if not self.authz.allows_device_group(membership, device.device_group_id):
                raise NotFoundError("device_not_found", f"Device {device_id} was not found.")
            if not device.is_enabled:
                continue
            collected[device.id] = device

        for group_id in group_ids:
            if not self.authz.allows_device_group(membership, group_id):
                continue
            for device in self.session.scalars(
                select(Device).where(
                    Device.organization_id == organization_id,
                    Device.device_group_id == group_id,
                    Device.is_enabled.is_(True),
                )
            ).all():
                if self.authz.allows_device_group(membership, device.device_group_id):
                    collected[device.id] = device

        for type_id in device_type_ids:
            for device in self.session.scalars(
                select(Device).where(
                    Device.organization_id == organization_id,
                    Device.device_type_id == type_id,
                    Device.is_enabled.is_(True),
                )
            ).all():
                if self.authz.allows_device_group(membership, device.device_group_id):
                    collected[device.id] = device

        if not collected:
            raise ValidationAppError(
                "no_deploy_targets",
                "No enabled devices matched the selected targets.",
            )
        return list(collected.values())

    def _counts(self, deployment_id: uuid.UUID) -> DeploymentCounts:
        raw = self.deployments.count_by_status(deployment_id=deployment_id)
        counts = DeploymentCounts(
            pending=raw.get(DeploymentDeviceStatus.PENDING.value, 0),
            queued=raw.get(DeploymentDeviceStatus.QUEUED.value, 0),
            updating=raw.get(DeploymentDeviceStatus.UPDATING.value, 0),
            succeeded=raw.get(DeploymentDeviceStatus.SUCCEEDED.value, 0),
            failed=raw.get(DeploymentDeviceStatus.FAILED.value, 0),
            cancelled=raw.get(DeploymentDeviceStatus.CANCELLED.value, 0),
            skipped=raw.get(DeploymentDeviceStatus.SKIPPED.value, 0),
            timed_out=raw.get(DeploymentDeviceStatus.TIMED_OUT.value, 0),
        )
        counts.total = (
            counts.pending
            + counts.queued
            + counts.updating
            + counts.succeeded
            + counts.failed
            + counts.cancelled
            + counts.skipped
            + counts.timed_out
        )
        return counts

    def _device_map(self, device_ids: list[uuid.UUID]) -> dict[uuid.UUID, Device]:
        if not device_ids:
            return {}
        rows = self.session.scalars(select(Device).where(Device.id.in_(device_ids))).all()
        return {row.id: row for row in rows}

    def _to_response(
        self,
        deployment: Deployment,
        *,
        include_devices: bool = False,
    ) -> DeploymentResponse:
        artifact = self.artifacts.get(organization_id=deployment.organization_id, artifact_id=deployment.artifact_id)
        devices_payload: list[DeploymentDeviceResponse] | None = None
        if include_devices:
            rows = self.deployments.list_devices(deployment_id=deployment.id)
            devices = self._device_map([row.device_id for row in rows])
            workload_key = deployment.workload_key
            endpoint_availability = {
                endpoint.device_id: endpoint.availability
                for endpoint in self.session.scalars(
                    select(ApplicationEndpoint).where(ApplicationEndpoint.deployment_id == deployment.id)
                )
            }
            software_rows = (
                self.software_rows.by_device_for_workload(
                    device_ids=[row.device_id for row in rows], workload_key=workload_key
                )
                if workload_key is not None
                else {}
            )
            # Also without uninstalled_at: it may be uninstalled from some of its devices only.
            uninstalls = uninstall_states(self.session, deployment.id)
            devices_payload = []
            for row in rows:
                software_row = software_rows.get(row.device_id)
                uninstall = uninstalls.get(row.device_id)
                device = devices.get(row.device_id)
                devices_payload.append(
                    DeploymentDeviceResponse(
                        id=row.id,
                        deployment_id=row.deployment_id,
                        device_id=row.device_id,
                        device_name=device.name if device else None,
                        device_last_seen_at=device.last_seen_at if device else None,
                        status=row.status,
                        progress_percent=software_row.progress_percent if software_row else None,
                        health=software_row.health if software_row else None,
                        reported_at=software_row.reported_at if software_row else None,
                        endpoint_availability=endpoint_availability.get(row.device_id),
                        activated_at=row.activated_at,
                        previous_deployment_id=row.previous_deployment_id,
                        # A crash after install is reported on the software row, not this one.
                        last_error=(
                            software_row.last_error
                            if software_row and software_row.health == "unhealthy" and software_row.last_error
                            else row.last_error
                        ),
                        uninstall_state=uninstall.state if uninstall else None,
                        uninstall_error=uninstall.last_error if uninstall else None,
                        created_at=row.created_at,
                        updated_at=row.updated_at,
                    )
                )
        return DeploymentResponse(
            id=deployment.id,
            organization_id=deployment.organization_id,
            artifact_id=deployment.artifact_id,
            artifact=ArtifactBrief.model_validate(artifact) if artifact is not None else None,
            kind=WorkloadKind(deployment.kind),
            workload_key=deployment.workload_key,
            spec=dict(deployment.spec or {}),
            overrides=dict(deployment.overrides or {}),
            name=deployment.name,
            target=dict(deployment.target or {}),
            rollout=dict(deployment.rollout or {}),
            status=deployment.status,
            provider=deployment.provider,
            provider_ref=deployment.provider_ref,
            counts=self._counts(deployment.id),
            created_by_user_id=deployment.created_by_user_id,
            rollback_of_deployment_id=deployment.rollback_of_deployment_id,
            rolled_back=self._rolled_back(deployment),
            has_previous=self._has_previous(deployment),
            previous=[
                PreviousVersion(deployment_id=key, name=name, version=version, devices=count)
                for key, name, version, count in self.deployments.previous_versions(deployment_id=deployment.id)
            ],
            secret_names=sorted(str(name) for name in (deployment.spec or {}).get("secret_env") or []),
            uninstalled_at=deployment.uninstalled_at,
            created_at=deployment.created_at,
            updated_at=deployment.updated_at,
            devices=devices_payload,
        )

    def _plan(
        self,
        *,
        membership: OrganizationMembership,
        organization_id: uuid.UUID,
        payload: DeploymentCreate,
        restore: Deployment | None = None,
        secret_values: dict[str, str] | None = None,
    ) -> _DeployPlan:
        """Everything a Deploy would do, computed without writing: settings, targets, outcomes.

        Raise the same errors a create would (port conflicts, a workload of another kind, ...).
        """
        artifact = self._require_artifact(organization_id, payload.artifact_id)
        kind = workload_kind(artifact)
        if restore is None:
            refuse_removed_kind(artifact.kind)
            if HUB_SLUG in (artifact.metadata_ or {}):
                raise ValidationAppError(
                    "install_from_hub", f"{artifact.name} is a MeteorHub app. Install it from MeteorHub."
                )
        if restore is not None:
            secrets = DeploymentSecrets(self.session, _settings()).values(restore.id)
            spec = dict(restore.spec)
            overrides = dict(restore.overrides or {})
        else:
            if secret_values is not None:
                secrets = dict(secret_values)
            elif payload.secrets_from_deployment_id is not None:
                source = self._require_deployment(organization_id, payload.secrets_from_deployment_id)
                stored = DeploymentSecrets(self.session, _settings()).values(source.id)
                secrets = {name: value for name, value in stored.items() if name not in payload.drop_secrets}
                secrets.update({name: value.get_secret_value() for name, value in payload.secrets.items()})
            else:
                secrets = {name: value.get_secret_value() for name, value in payload.secrets.items()}
            overrides = dict(payload.overrides)
            spec = effective_spec(artifact, overrides, sorted(secrets))
            if kind == WorkloadKind.DOCKER_COMPOSE and spec.get("registry_images"):
                self.authz.require(membership, "image.read")
                spec = RegistryImages(self.session).pin_all(organization_id, spec, None)
            spec = self._with_default_sdk_binding(artifact, kind, spec, overrides)
        self._require_bound_application(organization_id, spec, artifact)
        install = install_of(artifact, kind, spec)
        devices = self.expand_targets(
            membership=membership,
            organization_id=organization_id,
            device_ids=payload.target.device_ids,
            group_ids=payload.target.group_ids,
            device_type_ids=payload.target.device_type_ids,
        )
        if payload.endpoint is not None and kind == WorkloadKind.OS_UPDATE:
            raise ValidationAppError("endpoint_requires_container", "An OS update cannot be published on the internet.")
        # Devices without the workload's runtime (or whose agent cannot install
        # the kind) are skipped: they change no workload and bind nothing.
        mismatches: dict[uuid.UUID, str] = {}
        code = "agent_update_needed"
        images = RegistryImages(self.session)
        platforms = images.platforms(organization_id, spec)
        # A stack's services are in the artifact; a container's settings are the Deploy's own.
        uses_device = host_needs(kind.value, artifact.spec if kind == WorkloadKind.DOCKER_COMPOSE else spec)
        for device in devices:
            # A rollback goes back to what the device ran, also when the types changed since.
            mismatch = self._device_type_mismatch(device, artifact) if restore is None else None
            if mismatch is not None:
                code = "device_type_mismatch"
                mismatches[device.id] = mismatch
                continue
            if kind == WorkloadKind.OS_UPDATE:
                code = "os_update_mismatch"
                mismatch = self.os_mismatch(device, spec)
                if mismatch is None:
                    # A Kairos image in our registry knows its platforms: an image for
                    # another architecture would leave the device on its fallback. A
                    # .mender artifact is checked by the Mender client itself
                    # (device_types_compatible) and by compatible_device_types.
                    mismatch = images.platform_mismatch(platforms, device)
                if mismatch is not None:
                    mismatches[device.id] = mismatch
                continue
            mismatch = self.missing_feature(device, spec)
            code = "agent_update_needed"
            if mismatch is None:
                code = "image_platform_mismatch"
                mismatch = images.platform_mismatch(platforms, device)
            if mismatch is None and uses_device:
                code = "host_access_not_allowed"
                mismatch = self._host_access_mismatch(device, uses_device)
            if mismatch is not None:
                mismatches[device.id] = mismatch
        if mismatches and len(mismatches) == len(devices):
            raise ValidationAppError(code, next(reversed(mismatches.values())))
        capable = [
            device for device in devices if device.id not in mismatches and self.device_supports_kind(device, kind)
        ]
        self._reject_kind_change(install=install, devices=capable)
        self._reject_port_conflicts(
            install=install,
            devices=capable,
            endpoint_port=payload.endpoint.port if payload.endpoint is not None else None,
        )

        outcomes: list[_DeviceOutcome] = []
        for device in devices:
            existing = self.software_rows.get_by_workload(device_id=device.id, workload_key=install.workload_key)
            previous_desired = existing.desired_deployment_id if existing else None
            current = self.session.get(Deployment, previous_desired) if previous_desired else None
            if previous_desired is None and kind == WorkloadKind.OS_UPDATE:
                # A device's first OS deploy: Rollback returns to the OS it was flashed with,
                # through an earlier Deploy of that OS when there is one.
                previous_desired = self._deploy_of_running_os(organization_id, device, exclude=artifact.id)
            unsupported = mismatches.get(device.id) or self.unsupported_reason(device, kind)
            if unsupported is not None:
                outcome = _DeviceOutcome(device, previous_desired, current, install=False, reason=unsupported)
            elif not payload.force and _already_installed(existing, current, artifact.id, spec):
                outcome = _DeviceOutcome(
                    device, previous_desired, current, install=False, reason=ALREADY_INSTALLED_REASON, installed=True
                )
            else:
                outcome = _DeviceOutcome(device, previous_desired, current, install=True, reason=None)
            outcomes.append(outcome)

        endpoint_hostnames: dict[uuid.UUID, str] = {}
        if payload.endpoint is not None:
            # An app that is already installed can still be published, without a reinstall.
            publishable = [item.device for item in outcomes if item.install or item.installed]
            if not publishable:
                # Capability skips empty the list.
                raise ValidationAppError(
                    "endpoint_requires_capable_device",
                    f"None of the selected devices can run this {kind.value} artifact "
                    f"(need {_KIND_CAPABILITY.get(kind.value, kind.value)} on the device). Install the "
                    "runtime, let the agent heartbeat, then try again.",
                )
            self._check_endpoint_port(install=install, artifact_spec=artifact.spec or {}, port=payload.endpoint.port)
            endpoint_hostnames = self._plan_endpoint_hostnames(
                organization_id=organization_id,
                install=install,
                devices=publishable,
                spec=payload.endpoint,
            )
        return _DeployPlan(
            artifact=artifact,
            kind=kind,
            spec=spec,
            overrides=overrides,
            secrets=secrets,
            install=install,
            devices=devices,
            outcomes=outcomes,
            endpoint_hostnames=endpoint_hostnames,
        )

    def _with_default_sdk_binding(
        self,
        artifact: Artifact,
        kind: WorkloadKind,
        spec: dict[str, Any],
        overrides: dict[str, Any],
    ) -> dict[str, Any]:
        """Docker and Compose workloads get SDK credentials unless the Deploy opts out."""
        if kind not in {WorkloadKind.DOCKER, WorkloadKind.DOCKER_COMPOSE}:
            return spec
        if "meteorcloud" in overrides and overrides["meteorcloud"] is None:
            cleaned = dict(spec)
            cleaned.pop("meteorcloud", None)
            return cleaned
        if application_slug_from_spec(spec) is not None:
            return spec
        bound = dict(spec)
        bound["meteorcloud"] = {
            "application": default_application_slug(artifact.name),
            "environment": "production",
        }
        return bound

    def _require_bound_application(
        self, organization_id: uuid.UUID, spec: dict[str, Any], artifact: Artifact
    ) -> None:
        """A bound Deploy needs an enabled application; the device cannot mint a token otherwise.

        The artifact's default application may be missing until create provisions it.
        """
        binding = application_slug_from_spec(spec)
        if binding is None:
            return
        slug, _environment = binding
        application = self.session.scalar(
            select(Application).where(
                Application.organization_id == organization_id,
                Application.slug == slug,
            )
        )
        if application is not None and application.enabled:
            return
        if application is None and slug == default_application_slug(artifact.name):
            return
        raise application_unavailable(slug, exists=application is not None)

    def preview_deployment(
        self, *, actor: User, organization_id: uuid.UUID, payload: DeploymentCreate
    ) -> DeploymentPreview:
        """What creating this Deploy would do, per device, without writing anything."""
        membership = self._require_membership(organization_id, actor.id)
        self.authz.require(membership, "deployment.create")
        self._provider_or_404()
        plan = self._plan(membership=membership, organization_id=organization_id, payload=payload)
        current_artifacts = {
            artifact.id: artifact
            for artifact in self.session.scalars(
                select(Artifact).where(
                    Artifact.id.in_({item.current.artifact_id for item in plan.outcomes if item.current is not None})
                )
            )
        }
        rows: list[PreviewDevice] = []
        for item in plan.outcomes:
            current = None
            if item.current is not None and item.current.artifact_id in current_artifacts:
                was = current_artifacts[item.current.artifact_id]
                current = DeployedVersion(
                    deployment_id=item.current.id, artifact_id=was.id, name=was.name, version=was.version
                )
            rows.append(
                PreviewDevice(
                    device_id=item.device.id,
                    device_name=item.device.name,
                    action="install" if item.install else "skip",
                    reason=item.reason,
                    current=current,
                    public_hostname=plan.endpoint_hostnames.get(item.device.id),
                )
            )
        installs = sum(1 for row in rows if row.action == "install")
        return DeploymentPreview(
            artifact=ArtifactBrief.model_validate(plan.artifact),
            kind=plan.kind,
            workload_key=plan.install.workload_key,
            spec=plan.spec,
            overrides=plan.overrides,
            devices=rows,
            counts=PreviewCounts(install=installs, skip=len(rows) - installs, total=len(rows)),
        )

    def settings_in_use(
        self, *, actor: User, organization_id: uuid.UUID, artifact_id: uuid.UUID, devices: list[Device]
    ) -> list[SettingsInUse]:
        """What each device runs this artifact (any version) with; nothing for a device without it.

        A device that runs the artifact more than once is listed once for each.
        """
        membership = self._require_membership(organization_id, actor.id)
        self.authz.require(membership, "deployment.create")
        artifact = self._require_artifact(organization_id, artifact_id)
        # After a failed update the device still runs what it had.
        runs = case(
            (
                DeviceSoftware.sync_status.in_([SoftwareSyncStatus.FAILED.value, SoftwareSyncStatus.ROLLED_BACK.value]),
                func.coalesce(DeviceSoftware.installed_deployment_id, DeviceSoftware.desired_deployment_id),
            ),
            else_=DeviceSoftware.desired_deployment_id,
        )
        rows = self.session.execute(
            select(DeviceSoftware.device_id, Deployment, Artifact)
            .join(Deployment, Deployment.id == runs)
            .join(Artifact, Artifact.id == Deployment.artifact_id)
            .where(
                DeviceSoftware.organization_id == organization_id,
                DeviceSoftware.device_id.in_([device.id for device in devices]),
                DeviceSoftware.desired_deployment_id.is_not(None),
                DeviceSoftware.sync_status != SoftwareSyncStatus.CANCELLED.value,
                Artifact.kind == artifact.kind,
                func.lower(Artifact.name) == artifact.name.lower(),
            )
        ).all()
        settings: dict[uuid.UUID, tuple[dict[str, Any], dict[str, str]]] = {}
        for _, deployment, was in rows:
            if deployment.id not in settings:
                secrets = DeploymentSecrets(self.session, _settings()).values(deployment.id)
                own = own_settings(was, deployment.overrides or {})
                settings[deployment.id] = (with_new_variables(own, was, artifact, secrets), secrets)
        return [
            SettingsInUse(device_id, deployment, f"{was.name} {was.version}", *settings[deployment.id])
            for device_id, deployment, was in rows
        ]

    def create_deployment(
        self,
        *,
        actor: User,
        organization_id: uuid.UUID,
        payload: DeploymentCreate,
        rollback_of_deployment_id: uuid.UUID | None = None,
        restore: Deployment | None = None,
        secret_values: dict[str, str] | None = None,
    ) -> DeploymentResponse:
        """Record a Deploy of an artifact version and start it.

        ``restore`` (rollback) installs that Deploy's artifact, settings and secrets again instead
        of computing them from the payload. ``secret_values`` replaces ``payload.secrets`` for
        callers that already hold plain values (an app redeploy keeps the current ones).
        """
        membership = self._require_membership(organization_id, actor.id)
        self.authz.require(membership, "deployment.create")
        provider = self._provider_or_404()
        plan = self._plan(
            membership=membership,
            organization_id=organization_id,
            payload=payload,
            restore=restore,
            secret_values=secret_values,
        )
        artifact, kind, spec, overrides, secrets, install = (
            plan.artifact,
            plan.kind,
            plan.spec,
            plan.overrides,
            plan.secrets,
            plan.install,
        )
        binding = application_slug_from_spec(spec)
        if binding is not None and restore is None:
            ApplicationService(self.session).ensure_for_deploy(
                actor=actor,
                organization_id=organization_id,
                slug=binding[0],
                artifact_name=artifact.name,
            )
        devices = plan.devices
        all_device_ids = [device.id for device in devices]
        rollout = payload.rollout.to_record()
        progressive = rollout.get("strategy") in {"batched", "phased"}
        workload_key = install.workload_key

        # MeteorCloud always records Deploy history; the provider only executes it.
        deployment = Deployment(
            organization_id=organization_id,
            artifact_id=artifact.id,
            kind=kind.value,
            workload_key=workload_key,
            spec=spec,
            overrides=overrides,
            name=payload.name,
            target={
                "device_ids": [str(value) for value in payload.target.device_ids],
                "group_ids": [str(value) for value in payload.target.group_ids],
                "device_type_ids": [str(value) for value in payload.target.device_type_ids],
                "resolved_device_ids": [str(value) for value in all_device_ids],
            },
            rollout=rollout,
            status=DeploymentStatus.IN_PROGRESS.value,
            provider=self._provider_name if self._provider_name != "none" else "native",
            created_by_user_id=actor.id,
            rollback_of_deployment_id=rollback_of_deployment_id,
        )
        self.deployments.create(deployment)
        if secrets:
            DeploymentSecrets(self.session, _settings()).store(deployment.id, secrets)

        deploy_ids: list[uuid.UUID] = []
        already_installed_ids: list[uuid.UUID] = []
        for item in plan.outcomes:
            if item.install:
                # Progressive rollouts start queued; the engine picks the first wave below.
                status = DeploymentDeviceStatus.QUEUED.value if progressive else DeploymentDeviceStatus.PENDING.value
                deploy_ids.append(item.device.id)
            else:
                status = DeploymentDeviceStatus.SKIPPED.value
                if item.installed:
                    already_installed_ids.append(item.device.id)
            self.deployments.create_device(
                DeploymentDevice(
                    deployment_id=deployment.id,
                    device_id=item.device.id,
                    status=status,
                    previous_deployment_id=item.previous_desired,
                    last_error=item.reason,
                )
            )
        self.session.flush()

        now = datetime.now(UTC)
        rows = self.deployments.list_devices(deployment_id=deployment.id)
        state: dict[str, Any] | None = None
        config = config_from_rollout(rollout, len(deploy_ids)) if progressive else None
        if config is not None:
            # Target order, so batched keeps picking the first batch_size devices.
            position = {device_id: index for index, device_id in enumerate(all_device_ids)}
            ordered = sorted(rows, key=lambda row: position.get(row.device_id, len(position)))
            tick = plan_tick(self._rollout_rows(deployment, ordered, config), {}, config, now)
            activate_ids = tick.ids_to_activate
            state = tick.new_state
        else:
            activate_ids = list(deploy_ids)
        activate_set = set(activate_ids)
        for row in rows:
            if row.device_id in activate_set:
                row.status = DeploymentDeviceStatus.PENDING.value
                row.activated_at = now
        rollout = {
            **rollout,
            "activated_device_ids": [str(value) for value in activate_ids],
            "batch_released_at": now.isoformat(),
        }
        if state is not None and rollout.get("strategy") == "phased":
            rollout["state"] = state
        deployment.rollout = rollout
        flag_modified(deployment, "rollout")
        self.session.flush()

        if payload.endpoint is not None:
            for device_id, hostname in plan.endpoint_hostnames.items():
                self._attach_endpoint(
                    actor=actor,
                    organization_id=organization_id,
                    deployment_id=deployment.id,
                    device_id=device_id,
                    install=install,
                    spec=payload.endpoint,
                    hostname=hostname,
                )

        if activate_ids:
            provider_ref = provider.deploy(
                organization_id=organization_id,
                deployment_id=deployment.id,
                device_ids=activate_ids,
                rollout=rollout,
                created_by_user_id=actor.id,
            )
            deployment.provider_ref = provider_ref or None
        elif not deploy_ids:
            deployment.status = DeploymentStatus.COMPLETED.value
            deployment.provider_ref = None

        # After the devices' software rows: cancel, rollback and uninstall lock them in this order too.
        saved_groups = self._groups_to_save(membership, deployment, payload)
        if saved_groups:
            deployment.target = {**deployment.target, "saved_group_ids": [str(value) for value in saved_groups]}
            group_apps.save(self.session, deployment=deployment, group_ids=saved_groups, user_id=actor.id)

        # In the same commit: an ordered Deploy always has its audit row, and never fails after it.
        self.audit.record(
            actor=actor,
            organization_id=organization_id,
            action="deployment.create",
            resource_type="deployment",
            resource_id=deployment.id,
            metadata={
                "artifact_id": str(artifact.id),
                "artifact": install.label,
                "overrides": sorted(overrides),
                "secret_names": sorted(secrets),
                "device_count": len(all_device_ids),
                "deployed_count": len(activate_ids),
                "queued_count": len(deploy_ids) - len(activate_ids),
                "skipped_count": len(all_device_ids) - len(deploy_ids),
                "already_installed_count": len(already_installed_ids),
                "force": payload.force,
                "name": deployment.name,
                "provider": deployment.provider,
                "provider_ref": deployment.provider_ref,
                "rollout": rollout.get("strategy"),
                **({"saved_to_groups": [str(value) for value in saved_groups]} if saved_groups else {}),
            },
        )
        self.session.commit()
        self.session.refresh(deployment)
        DEPLOYMENTS_CREATED.labels(strategy=str(rollout.get("strategy") or "immediate")).inc()
        if deployment.status == DeploymentStatus.COMPLETED.value:
            DEPLOYMENTS_FINISHED.labels(status=DeploymentStatus.COMPLETED.value).inc()
        return self._to_response(deployment, include_devices=True)

    def _groups_to_save(
        self, membership: OrganizationMembership, deployment: Deployment, payload: DeploymentCreate
    ) -> list[uuid.UUID]:
        """The targeted groups whose list of apps gets this Deploy. An OS is not an app."""
        if not payload.save_to_groups or not payload.target.group_ids:
            return []
        if deployment.kind == WorkloadKind.OS_UPDATE.value:
            return []
        found = self.session.scalars(
            select(DeviceGroup.id).where(
                DeviceGroup.organization_id == deployment.organization_id,
                DeviceGroup.id.in_(payload.target.group_ids),
            )
        ).all()
        return [group_id for group_id in found if self.authz.allows_device_group(membership, group_id)]

    def _reject_kind_change(self, *, install: Install, devices: list[Device]) -> None:
        """Refuse replacing a workload with one of another kind under the same name.

        A container named ``web`` and a Compose project ``web`` share the workload key, so the
        new Deploy would silently take over the other app (and rollback would cross kinds).
        """
        kind_value = install.kind.value
        workload_key = install.workload_key
        clashes: list[str] = []
        for device in devices:
            existing = self.software_rows.get_by_workload(device_id=device.id, workload_key=workload_key)
            if existing is not None and _kind_value(existing.kind) != kind_value:
                existing_kind = _kind_value(existing.kind)
                clashes.append(f"{device.name} ({_KIND_LABELS.get(existing_kind, existing_kind)})")
        if clashes:
            shown = ", ".join(clashes[:5]) + (f" and {len(clashes) - 5} more" if len(clashes) > 5 else "")
            raise ConflictError(
                "workload_kind_mismatch",
                f"'{workload_key}' already runs as a different kind on {shown}. A "
                f"{_KIND_LABELS.get(kind_value, kind_value)} cannot replace it; give it a different "
                "name (unit, container or project name).",
            )

    def _ports_used_by_other_workloads(self, *, device_id: uuid.UUID, workload_key: str) -> dict[tuple[int, str], str]:
        """Device ports already claimed by other workloads: docker bindings and public addresses.

        Compose and systemd apps only declare ports through an endpoint, so a port they bind
        without one is invisible here; the agent then reports the bind error on install.
        """
        used: dict[tuple[int, str], str] = {}
        for row in self.software_rows.list_for_device(device_id=device_id):
            if row.workload_key == workload_key:
                continue  # the same workload is replaced, not run alongside
            kind = row.kind.value if hasattr(row.kind, "value") else str(row.kind)
            if kind != WorkloadKind.DOCKER.value:
                continue
            for binding in docker_host_ports(dict(row.desired_spec or {})):
                used.setdefault((binding.port, binding.protocol), row.workload_key)
        for endpoint in EndpointRepository(self.session).list_for_device(device_id=device_id):
            if not endpoint.enabled or (workload_key and endpoint.workload_key == workload_key):
                continue
            owner = endpoint.workload_key or "a manually published app"
            used.setdefault((endpoint.port, "tcp"), f"{owner} (public address {endpoint.hostname})")
        return used

    def _reject_port_conflicts(
        self,
        *,
        install: Install,
        devices: list[Device],
        endpoint_port: int | None,
    ) -> None:
        """Refuse a Deploy that would bind a device port another workload already uses.

        Two workloads on one port means the second one fails to start (docker) or the public
        address routes to the wrong app, so it is caught here instead of on the device.
        """
        workload_key = install.workload_key
        wanted: set[tuple[int, str]] = set()
        if install.kind == WorkloadKind.DOCKER:
            wanted |= {(b.port, b.protocol) for b in docker_host_ports(dict(install.spec))}
        if endpoint_port is not None:
            wanted.add((endpoint_port, "tcp"))
        if not wanted:
            return
        problems: list[str] = []
        for device in devices:
            used = self._ports_used_by_other_workloads(device_id=device.id, workload_key=workload_key)
            for port, protocol in sorted(wanted & used.keys()):
                problems.append(f"port {port}/{protocol} on {device.name} is used by {used[(port, protocol)]}")
        if problems:
            shown = "; ".join(problems[:5]) + (f"; and {len(problems) - 5} more" if len(problems) > 5 else "")
            raise ConflictError(
                "device_port_in_use",
                f"{install.label} would clash with software already on the device: "
                f"{shown}. Use a different port or replace that workload first.",
            )

    @staticmethod
    def _check_endpoint_port(*, install: Install, artifact_spec: dict[str, Any], port: int) -> None:
        """The public address reaches ``<device>:<port>``, so something must publish that port on the device."""
        if install.kind == WorkloadKind.DOCKER:
            bindings = [b for b in docker_host_ports(dict(install.spec)) if b.protocol == "tcp"]
            owner = "This container"
        elif install.kind == WorkloadKind.DOCKER_COMPOSE and artifact_spec.get("services"):
            # A stack from the stack builder lists its services; an uploaded Compose file is not read here.
            bindings = [
                b
                for service in artifact_spec["services"]
                for b in docker_host_ports({"ports": service.get("ports") or []})
                if b.protocol == "tcp"
            ]
            owner = "This stack"
        else:
            return
        # The tunnel connects to <device WireGuard IP>:<port>, so the port is the host side.
        match = next((b for b in bindings if b.port == port), None)
        if match is None and any(s.get("network_mode") == "host" for s in artifact_spec.get("services") or []):
            return  # a service on the device's own network may serve it; only the app knows
        if match is None:
            listed = ", ".join(str(b.port) for b in bindings)
            raise ValidationAppError(
                "endpoint_port_mismatch",
                f"{owner} publishes device port {listed}, not {port}. Publish one of those, or map the "
                f'port first (ports "{port}:<container port>").'
                if bindings
                else f"{owner} publishes no fixed TCP port on the device, so nothing listens on {port}. "
                f'Add a ports entry such as "{port}:80" (device port:container port).',
            )
        if match.loopback_only:
            raise ValidationAppError(
                "endpoint_port_loopback",
                f"Port {port} is bound to {match.host_ip} only, so the public address "
                'cannot reach it. Publish it on all interfaces (e.g. "8080:80").',
            )

    def _current_endpoint(self, *, organization_id: uuid.UUID, device_id: uuid.UUID, workload_key: str):
        """The app's public address on the device, which a redeploy keeps (enabled first, then by name)."""
        return min(
            (
                row
                for row in EndpointRepository(self.session).list_for_device(device_id=device_id)
                if row.organization_id == organization_id and row.workload_key == workload_key
            ),
            key=lambda row: (not row.enabled, row.hostname),
            default=None,
        )

    def _plan_endpoint_hostnames(
        self,
        *,
        organization_id: uuid.UUID,
        install: Install,
        devices: list[Device],
        spec: EndpointSpec,
    ) -> dict[uuid.UUID, str]:
        """The public address of the app on each device, checked before anything is written.

        One fixed name fits one device. For several, the name carries ``{public_id}`` so each device
        gets its own, e.g. ``shop-{public_id}.example.com`` → ``shop-k7m2x.example.com``.
        Without a name, a device keeps the address the app already has, else gets the suggested one.
        """
        from app.endpoints.service import EndpointService
        from app.endpoints.validation import (
            PUBLIC_ID_PLACEHOLDER,
            HostnameRejected,
            render_device_hostname,
        )

        template = spec.hostname
        if template and len(devices) > 1 and PUBLIC_ID_PLACEHOLDER not in template:
            raise ValidationAppError(
                "endpoint_hostname_not_unique",
                f"{len(devices)} devices cannot share one address. Add {{public_id}} to the name so each "
                f"device gets its own, e.g. {template.split('.', 1)[0]}-{{public_id}}.{template.split('.', 1)[-1]}.",
            )
        endpoints = EndpointService(self.session)
        repository = EndpointRepository(self.session)
        chosen: dict[uuid.UUID, str] = {}
        problems: list[str] = []
        for device in devices:
            current = self._current_endpoint(
                organization_id=organization_id, device_id=device.id, workload_key=install.workload_key
            )
            if template:
                hostname = render_device_hostname(template, device_public_id=device.public_id)
            elif current is not None:
                hostname = current.hostname
            else:
                hostname = endpoints.free_suggestion(device=device, app=install.app_name) or ""
                if not hostname:
                    problems.append(f"{device.name}: no free suggested address; choose a name")
                    continue
            if current is None or hostname != current.hostname:
                try:
                    hostname = endpoints.validate_device_hostname(hostname, device=device)
                except HostnameRejected as exc:
                    problems.append(f"{device.name}: {exc.message}" if len(devices) > 1 else exc.message)
                    continue
                taken = repository.get_by_hostname(hostname)
                if taken is not None and (current is None or taken.id != current.id):
                    problems.append(f"{hostname} is already in use")
                    continue
            chosen[device.id] = hostname
        if problems:
            shown = "; ".join(problems[:5]) + (f"; and {len(problems) - 5} more" if len(problems) > 5 else "")
            raise ValidationAppError("invalid_hostname", f"Cannot publish: {shown}.")
        return chosen

    def _attach_endpoint(
        self,
        *,
        actor: User,
        organization_id: uuid.UUID,
        deployment_id: uuid.UUID,
        device_id: uuid.UUID,
        install: Install,
        spec: EndpointSpec,
        hostname: str,
    ) -> None:
        # The endpoint service checks the permission, for the device's group.
        from app.endpoints.schemas import EndpointCreate
        from app.endpoints.service import EndpointService

        endpoints = EndpointService(self.session)
        workload_key = install.workload_key
        # Redeploying an app that already has a public address keeps that address unless renamed.
        current = self._current_endpoint(
            organization_id=organization_id, device_id=device_id, workload_key=workload_key
        )
        if current is not None:
            endpoints.reattach_endpoint(
                actor=actor,
                organization_id=organization_id,
                row=current,
                deployment_id=deployment_id,
                port=spec.port,
                protocol=spec.protocol,
                hostname=hostname,
            )
            return
        endpoints.create_endpoint(
            actor=actor,
            organization_id=organization_id,
            payload=EndpointCreate(
                device_id=device_id,
                hostname=hostname,
                port=spec.port,
                protocol=spec.protocol,
                deployment_id=deployment_id,
                workload_key=workload_key,
            ),
            commit=False,
        )

    def list_deployments(
        self,
        *,
        actor: User,
        organization_id: uuid.UUID,
        status: str | None = None,
        artifact_id: uuid.UUID | None = None,
        artifact_name: str | None = None,
        device_id: uuid.UUID | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> Page[DeploymentResponse]:
        membership = self._require_membership(organization_id, actor.id)
        self.authz.require(membership, "deployment.read")
        self._provider_or_404()
        items, total = self.deployments.list_paginated(
            organization_id=organization_id,
            status=status,
            artifact_id=artifact_id,
            artifact_name=artifact_name,
            device_id=device_id,
            page=page,
            page_size=page_size,
        )
        return Page[DeploymentResponse](
            items=[self._to_response(item) for item in items],
            total=total,
            page=page,
            page_size=page_size,
        )

    def get_deployment(
        self,
        *,
        actor: User,
        organization_id: uuid.UUID,
        deployment_id: uuid.UUID,
    ) -> DeploymentResponse:
        membership = self._require_membership(organization_id, actor.id)
        self.authz.require(membership, "deployment.read")
        self._provider_or_404()
        deployment = self._require_deployment(organization_id, deployment_id)
        return self._to_response(deployment, include_devices=True)

    def cancel_deployment(
        self,
        *,
        actor: User,
        organization_id: uuid.UUID,
        deployment_id: uuid.UUID,
    ) -> DeploymentResponse:
        membership = self._require_membership(organization_id, actor.id)
        self.authz.require(membership, "deployment.cancel")
        provider = self._provider_or_404()
        self._require_deployment(organization_id, deployment_id)
        deployment = self._lock_deployment(deployment_id)
        assert deployment is not None
        if deployment.status not in _CANCELLABLE_STATUSES:
            raise ConflictError(
                "deployment_not_cancellable",
                "Only in-progress or paused deployments can be cancelled.",
            )
        provider.cancel(organization_id=organization_id, deployment_id=deployment_id)
        self.session.refresh(deployment)
        if deployment.status in _CANCELLABLE_STATUSES:
            # Providers that only talk to a vendor still leave local history to us.
            open_statuses = {
                DeploymentDeviceStatus.PENDING.value,
                DeploymentDeviceStatus.QUEUED.value,
                DeploymentDeviceStatus.UPDATING.value,
            }
            for row in self.deployments.list_devices(deployment_id=deployment.id):
                if row.status in open_statuses:
                    row.status = DeploymentDeviceStatus.CANCELLED.value
            deployment.status = DeploymentStatus.CANCELLED.value
            self.session.flush()
        group_apps.go_back(self.session, deployment)
        group_apps.rollback_cancelled(self.session, deployment, actor.id)
        self.audit.record(
            actor=actor,
            organization_id=organization_id,
            action="deployment.cancel",
            resource_type="deployment",
            resource_id=deployment.id,
            metadata={"status": deployment.status},
        )
        self.session.commit()
        if deployment.status == DeploymentStatus.CANCELLED.value:
            DEPLOYMENTS_FINISHED.labels(status=DeploymentStatus.CANCELLED.value).inc()
        return self._to_response(deployment, include_devices=True)

    def pause_deployment(
        self,
        *,
        actor: User,
        organization_id: uuid.UUID,
        deployment_id: uuid.UUID,
    ) -> DeploymentResponse:
        """Stop activating new devices; activated devices keep installing and reporting."""
        membership = self._require_membership(organization_id, actor.id)
        self.authz.require(membership, "deployment.cancel")
        self._provider_or_404()
        self._require_deployment(organization_id, deployment_id)
        deployment = self._lock_deployment(deployment_id)
        assert deployment is not None
        if deployment.status != DeploymentStatus.IN_PROGRESS.value:
            raise ConflictError(
                "deployment_not_pausable",
                "Only in-progress deployments can be paused.",
            )
        if (deployment.rollout or {}).get("strategy") not in {"batched", "phased"}:
            raise ConflictError(
                "deployment_not_pausable",
                "Only batched or phased deployments can be paused.",
            )
        rollout = dict(deployment.rollout or {})
        rollout["state"] = {
            **(rollout.get("state") or {}),
            "paused_reason": PAUSE_MANUAL,
            "paused_at": datetime.now(UTC).isoformat(),
        }
        deployment.rollout = rollout
        flag_modified(deployment, "rollout")
        deployment.status = DeploymentStatus.PAUSED.value
        self.session.flush()
        self.audit.record(
            actor=actor,
            organization_id=organization_id,
            action="deployment.pause",
            resource_type="deployment",
            resource_id=deployment.id,
            metadata={"reason": PAUSE_MANUAL},
        )
        self.session.commit()
        return self._to_response(deployment, include_devices=True)

    def resume_deployment(
        self,
        *,
        actor: User,
        organization_id: uuid.UUID,
        deployment_id: uuid.UUID,
    ) -> DeploymentResponse:
        """Clear the pause and tick at once; the failure threshold is checked again."""
        membership = self._require_membership(organization_id, actor.id)
        self.authz.require(membership, "deployment.create")
        self._provider_or_404()
        self._require_deployment(organization_id, deployment_id)
        deployment = self._lock_deployment(deployment_id)
        assert deployment is not None
        if deployment.status != DeploymentStatus.PAUSED.value:
            raise ConflictError(
                "deployment_not_paused",
                "Only paused deployments can be resumed.",
            )
        self._require_not_rolled_back(deployment)
        rollout = dict(deployment.rollout or {})
        state = dict(rollout.get("state") or {})
        reason = state.pop("paused_reason", None)
        state.pop("paused_at", None)
        rollout["state"] = state
        deployment.rollout = rollout
        flag_modified(deployment, "rollout")
        deployment.status = DeploymentStatus.IN_PROGRESS.value
        deployment = self.tick_deployment(deployment)
        self.audit.record(
            actor=actor,
            organization_id=organization_id,
            action="deployment.resume",
            resource_type="deployment",
            resource_id=deployment.id,
            metadata={"reason": reason, "status": deployment.status},
        )
        self.session.commit()
        return self._to_response(deployment, include_devices=True)

    def retry_failed(
        self,
        *,
        actor: User,
        organization_id: uuid.UUID,
        deployment_id: uuid.UUID,
    ) -> DeploymentResponse:
        membership = self._require_membership(organization_id, actor.id)
        self.authz.require(membership, "deployment.create")
        provider = self._provider_or_404()
        self._require_deployment(organization_id, deployment_id)
        deployment = self._lock_deployment(deployment_id)
        assert deployment is not None
        self._require_not_rolled_back(deployment)
        failed = [
            row
            for row in self.deployments.list_devices(deployment_id=deployment.id)
            if row.status == DeploymentDeviceStatus.FAILED.value
        ]
        if failed:
            moved_on = self._moved_on(deployment, [row.device_id for row in failed])
            failed = [row for row in failed if row.device_id not in moved_on]
            if not failed:
                raise ConflictError("deployment_replaced", _MOVED_ON_REASON)
        else:
            raise ValidationAppError(
                "no_failed_devices",
                "This deployment has no failed devices to retry.",
            )
        provider.retry_failed(
            organization_id=organization_id,
            deployment_id=deployment_id,
            device_ids=[row.device_id for row in failed],
        )
        self.session.refresh(deployment)
        if deployment.status in {
            DeploymentStatus.COMPLETED.value,
            DeploymentStatus.FAILED.value,
        }:
            deployment.status = DeploymentStatus.IN_PROGRESS.value
        self.session.flush()
        self.audit.record(
            actor=actor,
            organization_id=organization_id,
            action="deployment.retry_failed",
            resource_type="deployment",
            resource_id=deployment.id,
            metadata={"retried": len(failed)},
        )
        self.session.commit()
        return self._to_response(deployment, include_devices=True)

    def rollback_deployment(
        self,
        *,
        actor: User,
        organization_id: uuid.UUID,
        deployment_id: uuid.UUID,
        device_id: uuid.UUID | None = None,
    ) -> RollbackResponse:
        """Return every device that got this Deploy to the Deploy it ran before it.

        Devices are grouped by their own previous Deploy (one rollback Deploy per group), which is
        installed again with its artifact version, settings and secrets, so a fleet with mixed
        history never lands on something a device did not have. Devices with no previous Deploy
        (this one was a first install) are skipped: there is nothing to go back to. So are devices
        that run another Deploy of the software by now. ``device_id`` rolls back that device only,
        and the Deploy goes on for its other devices.
        """
        membership = self._require_membership(organization_id, actor.id)
        self.authz.require(membership, "deployment.rollback")
        self._provider_or_404()
        self._require_deployment(organization_id, deployment_id)
        # Lock first: a concurrent resume or tick must not activate devices after targets are read.
        original = self._lock_deployment(deployment_id)
        assert original is not None
        blocked = self._rollback_blocked(original, device_id)
        if blocked is not None:
            raise blocked
        groups, left_alone = self._rollback_groups(original, device_id)
        whole = device_id is None or self._only_device(original, device_id)

        # Validate every group before creating any Deploy, so a refusal leaves nothing half done.
        previous = {key: self._require_deployment(organization_id, key) for key in groups}
        artifacts = {key: self._require_artifact(organization_id, item.artifact_id) for key, item in previous.items()}
        all_ids = [device_id for ids in groups.values() for device_id in ids] + list(left_alone)
        devices_by_id = {
            device.id: device
            for device in self.session.scalars(
                select(Device).where(Device.organization_id == organization_id, Device.id.in_(all_ids))
            ).all()
        }
        for key, device_ids in groups.items():
            install = self._install(previous[key], artifacts[key])
            targets = [devices_by_id[device_id] for device_id in device_ids if device_id in devices_by_id]
            self._reject_kind_change(install=install, devices=targets)
            self._reject_port_conflicts(install=install, devices=targets, endpoint_port=None)

        if not whole:
            # The device reports on the rollback from now on. Left open, its row would hold up the
            # next wave of the Deploy for ever.
            for row in self.deployments.list_devices(deployment_id=original.id):
                if row.device_id == device_id and row.status in _OPEN_RESULTS:
                    row.status = DeploymentDeviceStatus.CANCELLED.value
                    row.last_error = "Rolled back on this device before it finished."

        base_name = f"Rollback of {original.name or str(original.id)[:8]}"
        if not whole:
            base_name += "".join(f" on {device.name}" for device in devices_by_id.values())
        # Largest group first: the console opens that one when there are several.
        ordered = sorted(groups.items(), key=lambda item: (-len(item[1]), str(item[0])))
        created: list[DeploymentResponse] = []
        failed: list[RollbackFailedGroup] = []
        for key, device_ids in ordered:
            artifact = artifacts[key]
            name = base_name if len(ordered) == 1 else f"{base_name} → {artifact.name} {artifact.version}"
            try:
                created.append(
                    self.create_deployment(
                        actor=actor,
                        organization_id=organization_id,
                        payload=DeploymentCreate(
                            artifact_id=artifact.id,
                            name=name[:255],
                            target=DeployTarget(device_ids=device_ids),
                            rollout=DeployRollout(strategy="immediate"),
                            # The earlier one may differ in its passwords only, which the check
                            # for an app that is already installed does not see.
                            force=True,
                        ),
                        # On a Deploy to several devices this would mark all of it as rolled back.
                        rollback_of_deployment_id=original.id if whole else None,
                        restore=previous[key],
                    )
                )
            except Exception as exc:
                # create_deployment commits each group, so earlier groups are already applied.
                # With nothing applied yet the error is the answer; otherwise report it per group.
                if not created:
                    raise
                self.session.rollback()
                logger.exception("rollback group to deployment %s failed", key)
                failed.append(
                    RollbackFailedGroup(
                        previous_deployment_id=key,
                        device_ids=device_ids,
                        code=exc.code if isinstance(exc, AppError) else "internal_error",
                        message=exc.message if isinstance(exc, AppError) else "Could not create this rollback.",
                    )
                )
        # Group creates already committed; keep returning them if the audit write fails.
        try:
            if whole:
                group_apps.go_back(self.session, original)
            self.audit.record(
                actor=actor,
                organization_id=organization_id,
                action="deployment.rollback",
                resource_type="deployment",
                resource_id=original.id,
                outcome="success" if not failed else "partial",
                metadata={
                    "created_deployment_ids": [str(item.id) for item in created],
                    "failed_previous_deployment_ids": [str(item.previous_deployment_id) for item in failed],
                    "skipped_devices": len(left_alone),
                    **({"device_id": str(device_id)} if device_id is not None else {}),
                },
            )
            self.session.commit()
        except Exception:
            self.session.rollback()
            logger.exception("audit write for deployment.rollback failed")
        skipped = [
            RollbackSkippedDevice(
                device_id=key,
                device_name=devices_by_id[key].name if key in devices_by_id else str(key),
                reason=reason,
            )
            for key, reason in left_alone.items()
        ]
        return RollbackResponse(deployments=created, skipped=skipped, failed=failed)

    def _deploy_of_running_os(
        self, organization_id: uuid.UUID, device: Device, *, exclude: uuid.UUID
    ) -> uuid.UUID | None:
        """The newest Deploy of the OS the device runs now (its reported engine and ``booted``
        artifact name) in the organization, other than one of artifact ``exclude``; None when
        there is none."""
        caps = (device.metadata_ or {}).get("capabilities")
        os_caps = caps.get("os") if isinstance(caps, dict) else None
        if not isinstance(os_caps, dict):
            return None
        engine, booted = os_caps.get("engine"), os_caps.get("booted")
        if not isinstance(engine, str) or not isinstance(booted, str) or not booted:
            return None
        candidates = self.session.scalars(
            select(Deployment)
            .where(
                Deployment.organization_id == organization_id,
                Deployment.kind == WorkloadKind.OS_UPDATE.value,
                Deployment.artifact_id != exclude,
            )
            .order_by(Deployment.created_at.desc())
        ).all()
        for candidate in candidates:
            spec = candidate.spec or {}
            if spec.get("artifact_name") == booted and spec.get("engine", "mender") == engine:
                return candidate.id
        return None

    def uninstall_deployment(
        self,
        *,
        actor: User,
        organization_id: uuid.UUID,
        deployment_id: uuid.UUID,
        delete_data: bool,
        device_ids: list[uuid.UUID] | None = None,
        device_id: uuid.UUID | None = None,
        commit: bool = True,
    ) -> UninstallResponse:
        """Remove this Deploy's software from the devices where it is current (see uninstall.py)."""
        return uninstall.uninstall_deployment(
            self,
            actor=actor,
            organization_id=organization_id,
            deployment_id=deployment_id,
            delete_data=delete_data,
            device_ids=device_ids,
            device_id=device_id,
            commit=commit,
        )

    def preview_uninstall(
        self,
        *,
        actor: User,
        organization_id: uuid.UUID,
        deployment_id: uuid.UUID,
        device_id: uuid.UUID | None = None,
    ) -> UninstallPreview:
        return uninstall.preview_uninstall(
            self, actor=actor, organization_id=organization_id, deployment_id=deployment_id, device_id=device_id
        )

    def _only_device(self, deployment: Deployment, device_id: uuid.UUID) -> bool:
        return all(row.device_id == device_id for row in self.deployments.list_devices(deployment_id=deployment.id))

    def _moved_on(self, deployment: Deployment, device_ids: list[uuid.UUID]) -> set[uuid.UUID]:
        """Those that got a later Deploy of the software, or had this one uninstalled.

        Cancelling a Deploy points its devices back at an earlier one: those still count as its own.
        """
        software = self.software_rows.by_device_for_workload(
            device_ids=device_ids, workload_key=deployment.workload_key
        )
        now_on = {key: row.desired_deployment_id for key, row in software.items() if row.desired_deployment_id}
        others = set(now_on.values()) - {deployment.id}
        later = (
            set(
                self.session.scalars(
                    select(Deployment.id).where(
                        Deployment.id.in_(others), Deployment.created_at > deployment.created_at
                    )
                )
            )
            if others
            else set()
        )
        moved = {key for key, deployment_id in now_on.items() if deployment_id in later}
        without = [device_id for device_id in device_ids if device_id not in now_on]
        return moved | uninstall.uninstalled_since(self.session, deployment, without)

    def _rollback_groups(
        self, original: Deployment, device_id: uuid.UUID | None = None
    ) -> tuple[dict[uuid.UUID, list[uuid.UUID]], dict[uuid.UUID, str]]:
        """Devices that received this Deploy, by the Deploy each goes back to; and why the others stay."""
        targets = self._rollback_targets(original, device_id)
        with_target = [key for key, target in targets.items() if target is not None]
        moved_on = self._moved_on(original, with_target) if with_target else set()
        groups: dict[uuid.UUID, list[uuid.UUID]] = {}
        left_alone: dict[uuid.UUID, str] = {}
        for key, target in targets.items():
            if target is None:
                left_alone[key] = _no_previous_reason(original)
            elif key in moved_on:
                left_alone[key] = _MOVED_ON_REASON
            else:
                groups.setdefault(target, []).append(key)
        return groups, left_alone

    def _rollback_targets(
        self, original: Deployment, device_id: uuid.UUID | None = None
    ) -> dict[uuid.UUID, uuid.UUID | None]:
        """The Deploy before this one, per device that received it; queued devices never changed."""
        return {
            row.device_id: self._rollback_target(original, row)
            for row in self.deployments.list_devices(deployment_id=original.id)
            if row.activated_at is not None
            and row.status != DeploymentDeviceStatus.SKIPPED.value
            and device_id in (None, row.device_id)
        }

    def _rollback_target(self, original: Deployment, row: DeploymentDevice) -> uuid.UUID | None:
        """The last earlier Deploy that worked on this device and installed something else.

        A first install has none. Earlier attempts that failed on the device, were cancelled or timed out
        there, or installed the very same version with the same settings and passwords are passed over: going
        back to them restores nothing. One without a result (replaced before the device reported on it) is
        taken only when it is what the device has, or when the device reported none as installed.
        An Uninstall ends the history: the device had no app after it.
        """
        candidate = row.previous_deployment_id
        any_worked = False
        unreported: uuid.UUID | None = None
        seen: set[uuid.UUID] = {original.id}
        while candidate is not None and candidate not in seen and len(seen) <= _ROLLBACK_HISTORY_DEPTH:
            seen.add(candidate)
            previous = self.session.get(Deployment, candidate)
            if previous is None or previous.uninstalled_at is not None:
                break
            on_device = self.session.scalar(
                select(DeploymentDevice).where(
                    DeploymentDevice.deployment_id == candidate, DeploymentDevice.device_id == row.device_id
                )
            )
            # Older Deploys may have no row for the device (it was set some other way): trust them.
            status = on_device.status if on_device is not None else DeploymentDeviceStatus.SUCCEEDED.value
            failed = status in _NOT_INSTALLED_RESULTS
            worked = status == DeploymentDeviceStatus.SUCCEEDED.value
            if not worked and not failed:
                software = self.software_rows.get_by_workload(
                    device_id=row.device_id, workload_key=original.workload_key
                )
                worked = software is not None and software.installed_deployment_id == candidate
            any_worked = any_worked or worked
            if not failed and not self._installs_the_same(previous, original):
                if worked:
                    return candidate
                unreported = unreported or candidate
            candidate = on_device.previous_deployment_id if on_device is not None else None
        return None if any_worked else unreported

    def _installs_the_same(self, one: Deployment, other: Deployment) -> bool:
        if one.artifact_id != other.artifact_id or (one.spec or {}) != (other.spec or {}):
            return False
        if not (one.spec or {}).get("secret_env"):
            return True
        secrets = DeploymentSecrets(self.session, _settings())
        try:
            return secrets.values(one.id) == secrets.values(other.id)
        except AppError:  # Not readable any more, so not a Deploy to go back to either.
            return True

    def _rollback_blocked(self, original: Deployment, device_id: uuid.UUID | None = None) -> AppError | None:
        """Why this Deploy cannot be rolled back now, or None."""
        if original.uninstalled_at is not None:
            return ConflictError(
                "deployment_uninstalled",
                "This deployment was uninstalled; deploy the version you want instead of rolling back.",
            )
        # Paused is allowed: activated devices may already run the bad version.
        if original.status == DeploymentStatus.IN_PROGRESS.value:
            return ConflictError(
                "deployment_still_in_progress",
                "Cancel, pause, or wait for the deployment to finish before rolling back.",
            )
        groups, left_alone = self._rollback_groups(original, device_id)
        if not groups and left_alone and all(reason == _MOVED_ON_REASON for reason in left_alone.values()):
            return ConflictError("deployment_replaced", _MOVED_ON_REASON)
        if not groups:
            return ValidationAppError(
                "no_previous_deployment",
                "No earlier OS update is recorded for these devices: they ran the OS they were flashed "
                "with. Upload that image's .mender as an os_update (same artifact_name) and deploy it "
                "to go back."
                if original.kind == WorkloadKind.OS_UPDATE.value
                else "No device of this deployment had another working version before it, so there is nothing "
                "to roll back to. To remove the app from the devices, use Uninstall.",
            )
        if device_id is not None:
            # Its rollback would be a Deploy that skips its only device.
            device = self.session.get(Device, device_id)
            reason = self.unsupported_reason(device, original.kind) if device is not None else None
            if reason is not None:
                return ValidationAppError("device_not_supported", reason)
        return None

    def preview_rollback(
        self,
        *,
        actor: User,
        organization_id: uuid.UUID,
        deployment_id: uuid.UUID,
        device_id: uuid.UUID | None = None,
    ) -> RollbackPreview:
        """Where a rollback would send each device; ``blocked_*`` says why it cannot run now."""
        membership = self._require_membership(organization_id, actor.id)
        self.authz.require(membership, "deployment.read")
        original = self._require_deployment(organization_id, deployment_id)
        groups, left_alone = self._rollback_groups(original, device_id)
        devices = self._device_map([key for ids in groups.values() for key in ids] + list(left_alone))
        previous = {
            item.id: item
            for item in self.session.scalars(select(Deployment).where(Deployment.id.in_(list(groups))))
            if item.organization_id == organization_id
        }
        artifacts = {
            artifact.id: artifact
            for artifact in self.session.scalars(
                select(Artifact).where(Artifact.id.in_({item.artifact_id for item in previous.values()}))
            )
        }
        ordered = sorted(groups.items(), key=lambda item: (-len(item[1]), str(item[0])))
        blocked = self._rollback_blocked(original, device_id)
        return RollbackPreview(
            groups=[
                RollbackPreviewGroup(
                    previous_deployment_id=key,
                    artifact=(
                        ArtifactBrief.model_validate(artifacts[previous[key].artifact_id])
                        if key in previous and previous[key].artifact_id in artifacts
                        else None
                    ),
                    device_ids=ids,
                    device_names=[devices[i].name if i in devices else str(i) for i in ids],
                )
                for key, ids in ordered
            ],
            skipped=[
                RollbackSkippedDevice(
                    device_id=key,
                    device_name=devices[key].name if key in devices else str(key),
                    reason=reason,
                )
                for key, reason in left_alone.items()
            ],
            blocked_code=blocked.code if blocked is not None else None,
            blocked_reason=blocked.message if blocked is not None else None,
        )

    def _lock_deployment(self, deployment_id: uuid.UUID) -> Deployment | None:
        """Re-load the row locked, so concurrent ticks serialize. FOR NO KEY UPDATE: another
        workload row may still come to point at this Deploy, or the two could deadlock."""
        return self.session.scalar(
            select(Deployment)
            .where(Deployment.id == deployment_id)
            .with_for_update(key_share=True)
            .execution_options(populate_existing=True)
        )

    def tick_deployment(self, deployment: Deployment) -> Deployment:
        """Advance the rollout and refresh status under a row lock (API replicas race)."""
        self.session.flush()
        locked = self._lock_deployment(deployment.id)
        if locked is None or locked.status != DeploymentStatus.IN_PROGRESS.value:
            return locked or deployment
        self._advance_rollout(locked)
        self.refresh_deployment_status(locked)
        self.session.flush()
        return locked

    def refresh_deployment_status(self, deployment: Deployment) -> None:
        """Mark deployment completed/failed when every device is terminal."""
        if deployment.status != DeploymentStatus.IN_PROGRESS.value:
            return
        counts = self._counts(deployment.id)
        open_count = counts.pending + counts.queued + counts.updating
        if open_count > 0:
            return
        # timed_out counts like failed: the device never confirmed the release.
        failed = counts.failed + counts.timed_out
        if failed > 0 and counts.succeeded == 0 and counts.cancelled == 0 and counts.skipped == 0:
            deployment.status = DeploymentStatus.FAILED.value
        elif counts.cancelled > 0 and counts.succeeded == 0 and failed == 0:
            deployment.status = DeploymentStatus.CANCELLED.value
        else:
            # Succeeded and/or skipped (and no open rows) counts as completed.
            deployment.status = DeploymentStatus.COMPLETED.value
        inc_after_commit(self.session, DEPLOYMENTS_FINISHED.labels(status=deployment.status))

    def _rollout_rows(
        self, deployment: Deployment, rows: list[DeploymentDevice], config: RolloutConfig
    ) -> list[RolloutRow]:
        """Engine view of the rows: device last_seen_at and current health when needed."""
        last_seen: dict[uuid.UUID, datetime | None] = {}
        if config.order_by_last_seen:
            last_seen = {
                device_id: device.last_seen_at
                for device_id, device in self._device_map([row.device_id for row in rows]).items()
            }
        unhealthy: set[uuid.UUID] = set()
        if config.failure_threshold_percent is not None:
            software = self.software_rows.by_device_for_workload(
                device_ids=[row.device_id for row in rows if row.status == DeploymentDeviceStatus.SUCCEEDED.value],
                workload_key=deployment.workload_key,
            )
            unhealthy = {
                device_id
                for device_id, item in software.items()
                if item.health == SoftwareHealth.UNHEALTHY.value and item.desired_deployment_id == deployment.id
            }
        return [
            RolloutRow(
                device_id=row.device_id,
                status=row.status,
                activated_at=row.activated_at,
                last_seen_at=last_seen.get(row.device_id),
                unhealthy=row.device_id in unhealthy,
            )
            for row in rows
        ]

    def _advance_rollout(self, deployment: Deployment) -> None:
        """One engine step for batched/phased Deploys: timeouts, pause, next activations."""
        rollout = dict(deployment.rollout or {})
        strategy = rollout.get("strategy")
        rows = self.deployments.list_devices(deployment_id=deployment.id)
        total = sum(1 for row in rows if row.status != DeploymentDeviceStatus.SKIPPED.value)
        config = config_from_rollout(rollout, total)
        if config is None:
            return
        state = dict(rollout.get("state") or {})
        if strategy == "batched":
            # Batched keeps no state; its delay counts from the last batch release.
            state = {"phase_started_at": rollout.get("batch_released_at")}
        now = datetime.now(UTC)
        plan = plan_tick(self._rollout_rows(deployment, rows, config), state, config, now)

        by_device = {row.device_id: row for row in rows}
        for device_id in plan.ids_to_time_out:
            row = by_device[device_id]
            row.status = DeploymentDeviceStatus.TIMED_OUT.value
            inc_after_commit(
                self.session,
                DEPLOYMENT_DEVICE_RESULTS.labels(status=DeploymentDeviceStatus.TIMED_OUT.value),
            )
            row.last_error = f"No report within {config.pending_timeout_seconds} seconds of activation."
        if plan.pause_reason is not None:
            deployment.status = DeploymentStatus.PAUSED.value

        if plan.ids_to_activate:
            try:
                provider = self._provider_or_404()
            except NotFoundError:
                self.session.flush()
                return
            for device_id in plan.ids_to_activate:
                row = by_device[device_id]
                row.status = DeploymentDeviceStatus.PENDING.value
                row.last_error = None
                row.activated_at = now
            provider.deploy(
                organization_id=deployment.organization_id,
                deployment_id=deployment.id,
                device_ids=list(plan.ids_to_activate),
                rollout=rollout,
                created_by_user_id=deployment.created_by_user_id or uuid.UUID(int=0),
            )
            rollout["activated_device_ids"] = sorted(str(row.device_id) for row in rows if row.activated_at is not None)
            rollout["batch_released_at"] = now.isoformat()
        if strategy == "phased":
            rollout["state"] = plan.new_state
        if rollout != deployment.rollout:
            deployment.rollout = rollout
            flag_modified(deployment, "rollout")
        self.session.flush()

    def sync_progress_from_software(
        self,
        *,
        organization_id: uuid.UUID,
        device_id: uuid.UUID,
        workload_key: str,
    ) -> None:
        """Update open deployment_devices from the current device_software row."""
        row = self.software_rows.get_by_workload(device_id=device_id, workload_key=workload_key)
        if row is None or row.organization_id != organization_id:
            return
        if row.desired_deployment_id is None:
            return

        status_map = {
            SoftwareSyncStatus.IN_SYNC.value: DeploymentDeviceStatus.SUCCEEDED.value,
            SoftwareSyncStatus.FAILED.value: DeploymentDeviceStatus.FAILED.value,
            # The device restored the previous version: a failure for the Deploy and its
            # phased failure budget (docs/fleet/rollback.md).
            SoftwareSyncStatus.ROLLED_BACK.value: DeploymentDeviceStatus.FAILED.value,
            SoftwareSyncStatus.UPDATING.value: DeploymentDeviceStatus.UPDATING.value,
            SoftwareSyncStatus.PENDING.value: DeploymentDeviceStatus.PENDING.value,
            SoftwareSyncStatus.CANCELLED.value: DeploymentDeviceStatus.CANCELLED.value,
        }
        mapped = status_map.get(row.sync_status)
        if mapped is None:
            return

        open_rows = self.deployments.list_active_for_device(
            organization_id=organization_id,
            device_id=device_id,
            deployment_id=row.desired_deployment_id,
        )
        # Lock touched Deploys in id order before writing their rows, so two
        # heartbeats (or a heartbeat and a tick) cannot deadlock on each other.
        for deployment_id in sorted({progress.deployment_id for progress in open_rows}):
            self._lock_deployment(deployment_id)
        touched_deployments: dict[uuid.UUID, Deployment] = {}
        for progress in open_rows:
            deployment = self.deployments.get(organization_id=organization_id, deployment_id=progress.deployment_id)
            status = mapped
            if (
                deployment is not None
                and (deployment.rollout or {}).get("strategy") == "phased"
                and row.sync_status == SoftwareSyncStatus.IN_SYNC.value
                and row.health == SoftwareHealth.UNHEALTHY.value
            ):
                # Installed but stopped or crashing: a failure for the phased budget.
                status = DeploymentDeviceStatus.FAILED.value
            if progress.status == DeploymentDeviceStatus.TIMED_OUT.value and status not in {
                DeploymentDeviceStatus.SUCCEEDED.value,
                DeploymentDeviceStatus.FAILED.value,
            }:
                # A late device may still finish, but never goes back to pending.
                continue
            if progress.status != status and status in _REPORTED_DEVICE_RESULTS:
                inc_after_commit(self.session, DEPLOYMENT_DEVICE_RESULTS.labels(status=status))
            progress.status = status
            progress.last_error = row.last_error
            if deployment is not None:
                touched_deployments[deployment.id] = deployment

        # Also refresh in-progress deployments that include this device so batched
        # rollouts can advance after delay_seconds even when this device has no
        # open rows left.
        for deployment in self.deployments.list_in_progress_for_device(
            organization_id=organization_id,
            device_id=device_id,
        ):
            touched_deployments.setdefault(deployment.id, deployment)

        # Flush so status aggregates see the updated deployment_devices rows.
        if open_rows:
            self.session.flush()
        for deployment_id in sorted(touched_deployments):
            self.tick_deployment(touched_deployments[deployment_id])
