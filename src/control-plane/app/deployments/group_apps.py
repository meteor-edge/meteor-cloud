"""The list of apps a device group should have: who writes it, and how a device compares to it.

A Deploy to a group puts its app on the group's list. Cancelling or rolling back that Deploy gives
the list what it had before, and uninstalling the app takes it off. The list installs nothing.
"""

from __future__ import annotations

import uuid
from collections.abc import Collection

from sqlalchemy import and_, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.artifacts.models import Artifact
from app.deployments.group_app_models import DeviceGroupApp
from app.deployments.models import Deployment, DeploymentStatus
from app.deployments.software_models import DeviceSoftware, SoftwareSyncStatus
from app.devices.models import DeviceGroup

# How many earlier Deploys of an app a list remembers.
_HISTORY = 20


def save(
    session: Session, *, deployment: Deployment, group_ids: Collection[uuid.UUID], user_id: uuid.UUID | None
) -> None:
    """Put the Deploy's app on these groups' lists, in place of the version that was there."""
    # Sorted: two Deploys to the same groups lock the rows in one order.
    for group_id in sorted(set(group_ids), key=str):
        session.execute(
            insert(DeviceGroupApp)
            .values(
                id=uuid.uuid4(),
                organization_id=deployment.organization_id,
                device_group_id=group_id,
                workload_key=deployment.workload_key,
                deployment_id=deployment.id,
                added_by_user_id=user_id,
            )
            .on_conflict_do_nothing(constraint="uq_device_group_apps_group_workload")
        )
        row = _locked(session, group_id, deployment.workload_key)
        if row is not None and row.deployment_id != deployment.id:
            row.earlier_deployment_ids = [str(row.deployment_id), *row.earlier_deployment_ids][:_HISTORY]
            row.deployment_id = deployment.id
            row.added_by_user_id = user_id
    session.flush()


def go_back(session: Session, deployment: Deployment) -> None:
    """The Deploy was called off: each list it was put on gets the version before, or loses the app.

    Versions that were called off too, failed on every device or were uninstalled are passed over.
    """
    for group_id in _saved_to(deployment):
        row = _locked(session, group_id, deployment.workload_key)
        if row is None or row.deployment_id != deployment.id:
            continue
        earlier = list(row.earlier_deployment_ids)
        while earlier:
            before = session.get(Deployment, uuid.UUID(earlier.pop(0)))
            if before is not None and not _called_off(session, before):
                row.deployment_id = before.id
                row.earlier_deployment_ids = earlier
                break
        else:
            session.delete(row)
    session.flush()


def rollback_cancelled(session: Session, rollback: Deployment, user_id: uuid.UUID | None) -> None:
    """A rollback was cancelled: its devices keep the version it took away, so the lists ask for that
    one again. Not while another part of the rollback stands, or when the list got a newer Deploy."""
    original_id = rollback.rollback_of_deployment_id
    original = session.get(Deployment, original_id) if original_id is not None else None
    if original is None or _called_off(session, original):
        return
    groups = []
    for group_id in _saved_to(original):
        row = _locked(session, group_id, original.workload_key)
        current = session.get(Deployment, row.deployment_id) if row is not None else None
        if session.get(DeviceGroup, group_id) is not None and (
            current is None or current.created_at < original.created_at
        ):
            groups.append(group_id)
    save(session, deployment=original, group_ids=groups, user_id=user_id)


def forget(session: Session, deployment: Deployment) -> None:
    """The Deploy was uninstalled: its app leaves the lists it was put on."""
    for group_id in _saved_to(deployment):
        row = _locked(session, group_id, deployment.workload_key)
        if row is not None and row.deployment_id == deployment.id:
            session.delete(row)
    session.flush()


def _saved_to(deployment: Deployment) -> list[uuid.UUID]:
    """The groups this Deploy was sent to and saved for. An entry that someone added from one
    device's Deploy is not among them: it stays when that device goes its own way."""
    return sorted((uuid.UUID(value) for value in (deployment.target or {}).get("saved_group_ids") or []), key=str)


def _locked(session: Session, group_id: uuid.UUID, workload_key: str) -> DeviceGroupApp | None:
    return session.scalar(
        select(DeviceGroupApp)
        .where(DeviceGroupApp.device_group_id == group_id, DeviceGroupApp.workload_key == workload_key)
        .with_for_update()
        .execution_options(populate_existing=True)
    )


def _called_off(session: Session, deployment: Deployment) -> bool:
    if deployment.uninstalled_at is not None:
        return True
    # "failed" means on every device.
    if deployment.status in {DeploymentStatus.CANCELLED.value, DeploymentStatus.FAILED.value}:
        return True
    rolled_back = select(Deployment.id).where(
        Deployment.rollback_of_deployment_id == deployment.id, Deployment.status != DeploymentStatus.CANCELLED.value
    )
    return session.scalar(rolled_back.limit(1)) is not None


def has_app():
    """The device has the app or is getting it: not after a cancelled first install or an uninstall."""
    return and_(
        or_(DeviceSoftware.desired_deployment_id.is_not(None), DeviceSoftware.installed_deployment_id.is_not(None)),
        DeviceSoftware.sync_status != SoftwareSyncStatus.UNINSTALLING.value,
    )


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
