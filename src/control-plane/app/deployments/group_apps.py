"""The list of apps a device group should have: who writes it, and how a device compares to it.

A Deploy to a group puts its app on the group's list. Cancelling or rolling back that Deploy gives
the list what it had before, and uninstalling the app takes it off. The list installs nothing.
"""

from __future__ import annotations

import uuid
from collections.abc import Collection

from sqlalchemy import case, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.artifacts.models import Artifact
from app.deployments.group_app_models import DeviceGroupApp
from app.deployments.models import Deployment
from app.deployments.software_models import DeviceSoftware, SoftwareSyncStatus
from app.devices.models import Device


def save(
    session: Session, *, deployment: Deployment, group_ids: Collection[uuid.UUID], user_id: uuid.UUID | None
) -> None:
    """Put the Deploy's app on these groups' lists, in place of the version that was there."""
    # Sorted: two Deploys to the same groups lock the rows in one order.
    for group_id in sorted(set(group_ids), key=str):
        statement = insert(DeviceGroupApp).values(
            id=uuid.uuid4(),
            organization_id=deployment.organization_id,
            device_group_id=group_id,
            workload_key=deployment.workload_key,
            deployment_id=deployment.id,
            added_by_user_id=user_id,
        )
        same = DeviceGroupApp.deployment_id == deployment.id
        session.execute(
            statement.on_conflict_do_update(
                constraint="uq_device_group_apps_group_workload",
                set_={
                    "deployment_id": deployment.id,
                    "previous_deployment_id": case(
                        (same, DeviceGroupApp.previous_deployment_id), else_=DeviceGroupApp.deployment_id
                    ),
                    "added_by_user_id": user_id,
                    "updated_at": func.now(),
                },
            )
        )


def go_back(session: Session, deployment: Deployment) -> None:
    """The Deploy was called off: each list that has it gets what it had before, or loses the app."""
    for row in _rows_of(session, deployment):
        before = session.get(Deployment, row.previous_deployment_id) if row.previous_deployment_id else None
        if before is None or before.uninstalled_at is not None:
            session.delete(row)
        else:
            row.deployment_id = before.id
            row.previous_deployment_id = None
    session.flush()


def forget_uninstalled(session: Session, deployment: Deployment, device_ids: Collection[uuid.UUID]) -> None:
    """The Deploy was uninstalled everywhere: its app leaves the lists it came from, and those of
    groups where no device has the app any more."""
    for row in _rows_of(session, deployment):
        session.delete(row)
    session.flush()
    groups = select(Device.device_group_id).where(Device.id.in_(device_ids), Device.device_group_id.is_not(None))
    left = (
        select(DeviceSoftware.id)
        .join(Device, Device.id == DeviceSoftware.device_id)
        .where(
            Device.device_group_id == DeviceGroupApp.device_group_id,
            DeviceSoftware.workload_key == DeviceGroupApp.workload_key,
            has_app(),
            DeviceSoftware.sync_status != SoftwareSyncStatus.UNINSTALLING.value,
        )
    )
    for row in session.scalars(
        select(DeviceGroupApp).where(
            DeviceGroupApp.workload_key == deployment.workload_key,
            DeviceGroupApp.device_group_id.in_(groups),
            ~left.exists(),
        )
    ).all():
        session.delete(row)
    session.flush()


def _rows_of(session: Session, deployment: Deployment) -> list[DeviceGroupApp]:
    """The list entries of the groups this Deploy was sent to. An entry added from one device's
    Deploy stays when that device goes its own way."""
    sent_to = [uuid.UUID(value) for value in (deployment.target or {}).get("group_ids") or []]
    return list(
        session.scalars(
            select(DeviceGroupApp)
            .where(DeviceGroupApp.deployment_id == deployment.id, DeviceGroupApp.device_group_id.in_(sent_to))
            .order_by(DeviceGroupApp.device_group_id)
            .with_for_update()
        ).all()
    )


def has_app():
    """The device has the app or is getting it (not so after a cancelled first install)."""
    return or_(DeviceSoftware.desired_deployment_id.is_not(None), DeviceSoftware.installed_deployment_id.is_not(None))


def same_version(wanted: Artifact, other: Artifact) -> bool:
    """Whether a device with ``other`` has the version the group asks for.

    One version can be several artifacts, one for each device type, and a MeteorHub app is a new
    artifact for each device. The earlier content of a tag that was pushed again is its own version.
    """
    if wanted.id == other.id:
        return True
    if wanted.hub_app is not None or other.hub_app is not None:
        return wanted.hub_app == other.hub_app and wanted.hub_version == other.hub_version
    return (
        wanted.kind == other.kind
        and wanted.name.lower() == other.name.lower()
        and wanted.version.lower() == other.version.lower()
        and wanted.tag_moved_at is None
        and other.tag_moved_at is None
    )


def variants(session: Session, wanted: Artifact) -> list[Artifact]:
    """The artifacts of this version, the group's own first."""
    if wanted.hub_app is not None or wanted.tag_moved_at is not None:
        return [wanted]
    others = session.scalars(
        select(Artifact)
        .where(
            Artifact.organization_id == wanted.organization_id,
            Artifact.id != wanted.id,
            Artifact.kind == wanted.kind,
            func.lower(Artifact.name) == wanted.name.lower(),
            func.lower(Artifact.version) == wanted.version.lower(),
            Artifact.hub_app.is_(None),
            Artifact.tag_moved_at.is_(None),
        )
        .order_by(Artifact.created_at.desc(), Artifact.id)
    ).all()
    return [wanted, *others]


def variant_for(candidates: list[Artifact], device_type_id: uuid.UUID | None) -> Artifact | None:
    """The one a device of this type can run."""
    return next(
        (item for item in candidates if not item.device_types or device_type_id in item.device_type_ids), None
    )
