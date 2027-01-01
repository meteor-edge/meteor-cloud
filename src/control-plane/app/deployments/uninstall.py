"""Uninstall a Deploy: remove its software from the devices where it is still current.

The device's desired software is cleared and a ``workload_uninstall`` action is queued for it in
the same transaction, so the device never sees the workload as desired again after it collected
the action. The device stops and removes the workload (containers, the images no other container
uses, its compose project or systemd unit, and its volumes when asked), then reports. On ``done``
the device's software row is deleted; on ``failed`` it shows the error and Uninstall can be run
again. Unlike other actions, an uninstall waits for a device that is away (``_UNINSTALL_TTL``).

Devices that moved on to another Deploy of the workload, or that never installed this one, are
left alone and listed as skipped.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from sqlalchemy import select

from app.core.exceptions import ConflictError
from app.deployments import group_apps
from app.deployments.kinds import WorkloadKind
from app.deployments.models import Deployment, DeploymentDevice, DeploymentStatus
from app.deployments.schemas import UninstallDevice, UninstallPreview, UninstallResponse
from app.deployments.software_models import DeviceSoftware, SoftwareSyncStatus
from app.device_actions.models import (
    KIND_WORKLOAD_UNINSTALL,
    STATE_FAILED,
    STATE_PENDING,
    DeviceAction,
)
from app.devices.models import Device

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from app.deployments.service import DeploymentService
    from app.identity.models import User

logger = logging.getLogger(__name__)

# A device that is away for weeks still uninstalls when it comes back.
_UNINSTALL_TTL = timedelta(days=90)

_MOVED_ON = "It runs another deployment of this software now."
_NOT_INSTALLED = "This deployment is not installed on it."
_OLD_AGENT = "Its meteorcli cannot uninstall software. Update meteorcli on it first."
_NOT_NATIVE = "Only deployments that MeteorCloud's agent installs can be uninstalled."
_IN_PROGRESS = "Cancel the deployment, or wait for it to finish, before uninstalling it."
_OS_UPDATE = "A device always runs an OS: roll this OS update back, or deploy another OS version, instead."


def _agent_can_uninstall(device: Device) -> bool:
    from app.device_actions.service import advertised_actions

    return KIND_WORKLOAD_UNINSTALL in (advertised_actions(device) or [])


def _current(deployment: Deployment, software: DeviceSoftware | None, owner: uuid.UUID | None) -> bool:
    """This Deploy is what the device runs or is getting, or its own Uninstall is waiting or failed.

    ``owner`` is the Deploy whose uninstall order ended the row's desired revision, if one did: that
    order owns the row until a Deploy writes it again, so another Deploy's Uninstall cannot replace
    it (and its data choice), and a failed one can run again even if the Deploy never installed.
    """
    if software is None:
        return False
    if software.desired_deployment_id is not None:
        return software.desired_deployment_id == deployment.id
    if owner is not None:
        return owner == deployment.id
    return software.installed_deployment_id == deployment.id


def uninstall_owners(session: Session, software: list[DeviceSoftware]) -> dict[uuid.UUID, uuid.UUID]:
    """Per device, the Deploy whose uninstall order is at the row's desired revision."""
    ended = {row.device_id: row.desired_revision for row in software if row.desired_deployment_id is None}
    if not ended:
        return {}
    workload_keys = {row.workload_key for row in software}
    actions = session.scalars(
        select(DeviceAction)
        .where(
            DeviceAction.device_id.in_(list(ended)),
            DeviceAction.workload_key.in_(workload_keys),
            DeviceAction.kind == KIND_WORKLOAD_UNINSTALL,
            DeviceAction.deployment_id.is_not(None),
        )
        .order_by(DeviceAction.created_at)
    ).all()
    owners: dict[uuid.UUID, uuid.UUID] = {}
    for action in actions:
        if action.revision == ended.get(action.device_id) and action.deployment_id is not None:
            owners[action.device_id] = action.deployment_id
    return owners


def uninstalled_since(session: Session, deployment: Deployment, device_ids: list[uuid.UUID]) -> set[uuid.UUID]:
    """The devices among ``device_ids`` told to uninstall the software after this Deploy, whichever Deploy it was."""
    if not device_ids:
        return set()
    return set(
        session.scalars(
            select(DeviceAction.device_id).where(
                DeviceAction.kind == KIND_WORKLOAD_UNINSTALL,
                DeviceAction.workload_key == deployment.workload_key,
                DeviceAction.device_id.in_(device_ids),
                DeviceAction.created_at > deployment.created_at,
            )
        )
    )


def _skip_reason(
    deployment: Deployment, device: Device, software: DeviceSoftware | None, owner: uuid.UUID | None
) -> str | None:
    if not _current(deployment, software, owner):
        other = owner or (software and (software.desired_deployment_id or software.installed_deployment_id))
        return _MOVED_ON if other and other != deployment.id else _NOT_INSTALLED
    if not _agent_can_uninstall(device):
        return _OLD_AGENT
    return None


def _blocked(deployment: Deployment) -> tuple[str, str] | None:
    if deployment.provider != "native":
        return "deployment_not_uninstallable", _NOT_NATIVE
    if deployment.kind == WorkloadKind.OS_UPDATE.value:
        return "deployment_not_uninstallable", _OS_UPDATE
    if deployment.status in {DeploymentStatus.IN_PROGRESS.value, DeploymentStatus.PAUSED.value}:
        return "deployment_still_in_progress", _IN_PROGRESS
    return None


def _plan(
    service: DeploymentService, deployment: Deployment, device_id: uuid.UUID | None = None
) -> tuple[list[tuple[DeploymentDevice, DeviceSoftware]], list[UninstallDevice], dict[uuid.UUID, Device]]:
    """Devices to uninstall from (with their software row), and the skipped ones with why."""
    rows = [
        row
        for row in service.deployments.list_devices(deployment_id=deployment.id)
        if device_id in (None, row.device_id)
    ]
    devices = service._device_map([row.device_id for row in rows])
    software = service.software_rows.by_device_for_workload(
        device_ids=[row.device_id for row in rows], workload_key=deployment.workload_key
    )
    owners = uninstall_owners(service.session, list(software.values()))
    targets: list[tuple[DeploymentDevice, DeviceSoftware]] = []
    skipped: list[UninstallDevice] = []
    for row in rows:
        device = devices.get(row.device_id)
        if device is None:
            continue
        current = software.get(row.device_id)
        reason = _skip_reason(deployment, device, current, owners.get(row.device_id))
        if reason is not None:
            skipped.append(UninstallDevice(device_id=device.id, device_name=device.name, reason=reason))
            continue
        assert current is not None
        targets.append((row, current))
    return targets, skipped, devices


def preview_uninstall(
    service: DeploymentService,
    *,
    actor: User,
    organization_id: uuid.UUID,
    deployment_id: uuid.UUID,
    device_id: uuid.UUID | None = None,
) -> UninstallPreview:
    membership = service._require_membership(organization_id, actor.id)
    service.authz.require(membership, "deployment.read")
    deployment = service._require_deployment(organization_id, deployment_id)
    targets, skipped, devices = _plan(service, deployment, device_id)
    blocked = _blocked(deployment)
    return UninstallPreview(
        devices=[
            UninstallDevice(device_id=row.device_id, device_name=devices[row.device_id].name) for row, _ in targets
        ],
        skipped=skipped,
        blocked_code=blocked[0] if blocked else None,
        blocked_reason=blocked[1] if blocked else None,
    )


def uninstall_deployment(
    service: DeploymentService,
    *,
    actor: User,
    organization_id: uuid.UUID,
    deployment_id: uuid.UUID,
    delete_data: bool,
    device_ids: list[uuid.UUID] | None = None,
    device_id: uuid.UUID | None = None,
    commit: bool = True,
) -> UninstallResponse:
    """``commit=False`` leaves the commit (and waking the devices) to a caller that orders several.

    ``device_id`` uninstalls from that device only, and leaves the Deploy as it is for the others.
    """
    membership = service._require_membership(organization_id, actor.id)
    service.authz.require(membership, "deployment.uninstall")
    service._require_deployment(organization_id, deployment_id)
    # Lock first: a concurrent resume, retry or rollout tick must not write desired software meanwhile.
    deployment = service._lock_deployment(deployment_id)
    assert deployment is not None
    blocked = _blocked(deployment)
    if blocked is not None:
        raise ConflictError(*blocked)
    targets, skipped, devices = _plan(service, deployment, device_id)
    if not targets:
        raise _nothing_to_uninstall(skipped)
    if device_ids is not None:
        confirmed = set(device_ids)
        if any(row.device_id not in confirmed for row, _ in targets):
            # E.g. a later Deploy was rolled back to this one: those devices were not shown.
            raise ConflictError(
                "uninstall_devices_changed",
                "The devices that run this deployment changed since you checked. Review them and confirm again.",
            )

    now = datetime.now(UTC)
    ordered: list[UninstallDevice] = []
    for _, planned in sorted(targets, key=lambda item: str(item[0].device_id)):
        device = devices[planned.device_id]
        # One order at a time per device, as for the other actions.
        service.session.scalar(select(Device.id).where(Device.id == device.id).with_for_update())
        # Deploys write the row under the same lock: decide again on what is committed now.
        software = service.software_rows.get_by_workload(
            device_id=device.id, workload_key=deployment.workload_key, for_update=True
        )
        owner = uninstall_owners(service.session, [software]).get(device.id) if software else None
        reason = _skip_reason(deployment, device, software, owner)
        if reason is not None or software is None:
            skipped.append(UninstallDevice(device_id=device.id, device_name=device.name, reason=reason))
            continue
        software.desired_deployment_id = None
        software.desired_revision = int(software.desired_revision or 0) + 1
        software.desired_spec = {}
        software.sync_status = SoftwareSyncStatus.UNINSTALLING.value
        software.progress_percent = 0
        software.last_error = None
        waiting = service.session.scalars(
            select(DeviceAction).where(
                DeviceAction.device_id == device.id,
                DeviceAction.workload_key == software.workload_key,
                DeviceAction.kind == KIND_WORKLOAD_UNINSTALL,
                DeviceAction.state == STATE_PENDING,
            )
        ).all()
        for row in waiting:
            # Replaced by this order (its revision and data choice).
            row.state = STATE_FAILED
            row.last_error = "Replaced by a newer uninstall."
            row.reported_at = now
        service.session.add(
            DeviceAction(
                organization_id=device.organization_id,
                device_id=device.id,
                kind=KIND_WORKLOAD_UNINSTALL,
                state=STATE_PENDING,
                workload_key=software.workload_key,
                delete_data=delete_data,
                revision=software.desired_revision,
                deployment_id=deployment.id,
                expires_at=now + _UNINSTALL_TTL,
                requested_by_user_id=actor.id,
                # Not the transaction's time: devices run several orders of one request in this order.
                created_at=datetime.now(UTC),
            )
        )
        ordered.append(UninstallDevice(device_id=device.id, device_name=device.name))
    if not ordered:
        raise _nothing_to_uninstall(skipped)
    if device_id is None or service._only_device(deployment, device_id):
        deployment.uninstalled_at = now
    if device_id is None:
        group_apps.forget_uninstalled(service.session, deployment, [item.device_id for item in ordered])
    service.session.flush()
    for item in ordered:
        _sync_endpoints(service.session, organization_id, item.device_id, deployment.workload_key)
    service.audit.record(
        actor=actor,
        organization_id=organization_id,
        action="deployment.uninstall",
        resource_type="deployment",
        resource_id=deployment.id,
        metadata={
            "workload_key": deployment.workload_key,
            "delete_data": delete_data,
            "device_ids": [str(item.device_id) for item in ordered],
            "skipped_devices": len(skipped),
        },
    )
    if not commit:
        service.session.flush()
        return UninstallResponse(devices=ordered, skipped=skipped)
    service.session.commit()
    from app.device_actions.service import DeviceActionService

    actions = DeviceActionService(service.session)
    for item in ordered:
        actions._wake(item.device_id)
    return UninstallResponse(devices=ordered, skipped=skipped)


def _nothing_to_uninstall(skipped: list[UninstallDevice]) -> ConflictError:
    return ConflictError(
        "nothing_to_uninstall",
        "No device runs this deployment now, so there is nothing to uninstall."
        + (f" {skipped[0].device_name}: {skipped[0].reason}" if len(skipped) == 1 else ""),
    )


def _sync_endpoints(session: Session, organization_id: uuid.UUID, device_id: uuid.UUID, workload_key: str) -> None:
    from app.endpoints.service import EndpointService

    try:
        with session.begin_nested():
            EndpointService(session).sync_from_software(
                organization_id=organization_id, device_id=device_id, workload_key=workload_key
            )
    except Exception:
        logger.exception("endpoint availability after an uninstall of %s on %s", workload_key, device_id)


def uninstall_reported(session: Session, device: Device, row: DeviceAction) -> None:
    """The device removed the workload (done) or could not (failed)."""
    if not row.workload_key:
        return
    # Locked: a Deploy that writes the row meanwhile waits, so it is not deleted under it.
    software = session.scalar(
        select(DeviceSoftware)
        .where(DeviceSoftware.device_id == device.id, DeviceSoftware.workload_key == row.workload_key)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    # A Deploy written after this uninstall owns the row now.
    if software is None or software.desired_deployment_id is not None:
        return
    if row.revision is not None and software.desired_revision != row.revision:
        return
    if row.state == STATE_FAILED:
        software.sync_status = SoftwareSyncStatus.FAILED.value
        software.last_error = f"Uninstall failed: {row.last_error or 'the device reported a failure.'}"[:2000]
        return
    session.delete(software)
    session.flush()
    _sync_endpoints(session, device.organization_id, device.id, row.workload_key)


def uninstall_states(session: Session, deployment_id: uuid.UUID) -> dict[uuid.UUID, DeviceAction]:
    """The newest uninstall action per device of a Deploy (detail view)."""
    rows = session.scalars(
        select(DeviceAction)
        .where(DeviceAction.deployment_id == deployment_id, DeviceAction.kind == KIND_WORKLOAD_UNINSTALL)
        .order_by(DeviceAction.created_at)
    ).all()
    return {row.device_id: row for row in rows}
