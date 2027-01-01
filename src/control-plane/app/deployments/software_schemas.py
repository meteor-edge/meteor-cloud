"""Schemas for device software (desired vs installed)."""

from __future__ import annotations

import enum
import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.deployments.kinds import WorkloadKind
from app.deployments.snapshot_schemas import WorkloadSnapshot
from app.deployments.software_models import SoftwareHealth, SoftwareSyncStatus


class DeploySummary(BaseModel):
    """The Deploy a workload points at and the artifact version it installs."""

    deployment_id: uuid.UUID
    deployment_name: str | None = None
    artifact_id: uuid.UUID
    name: str
    version: str
    kind: WorkloadKind
    # When that Deploy was made: the device page lists its software newest Deploy first.
    deployed_at: datetime | None = None
    # The MeteorHub app it is an install of.
    hub_app: str | None = None


class NewerVersion(BaseModel):
    """A newer upload of the artifact a workload runs, for this device's type."""

    artifact_id: uuid.UUID
    version: str


class SoftwareDisk(BaseModel):
    """What a workload takes on the device's disk, in bytes."""

    # Images that several workloads share count for each of them.
    images: int
    # Volumes, and what its containers wrote in their own filesystems.
    data: int
    logs: int


class DeviceSoftwareResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    organization_id: uuid.UUID
    device_id: uuid.UUID
    workload_key: str
    kind: WorkloadKind
    desired_deployment_id: uuid.UUID | None
    desired_revision: int
    desired_spec: dict[str, Any]
    desired: DeploySummary | None = None
    installed_deployment_id: uuid.UUID | None
    installed_version: str | None
    installed: DeploySummary | None = None
    # The newest version of the desired artifact when it is not the one deployed; None otherwise.
    newer: NewerVersion | None = None
    # The device had another Deploy of this software before: a rollback may have something to go back to.
    has_previous: bool = False
    # The Deploy that an uninstall acts on: the desired one, or the one whose uninstall failed.
    uninstall_deployment_id: uuid.UUID | None = None
    health: str
    sync_status: str
    progress_percent: int
    attempt_count: int
    last_error: str | None
    stopped_by_user: bool = False
    # OS updates: the A/B update phase while one runs.
    phase: str | None = None
    # From the last snapshot; None without one, and for systemd units.
    disk: SoftwareDisk | None = None
    reported_at: datetime | None
    created_at: datetime
    updated_at: datetime


class DeviceSoftwareDetailResponse(DeviceSoftwareResponse):
    snapshot: WorkloadSnapshot | None
    snapshot_at: datetime | None
    # Workload actions this device's agent runs (empty: an agent without them).
    supported_actions: list[str]
    can_manage: bool


class GroupApp(BaseModel):
    """One app of a group: on its list, in the version it asks for, or only on some of its
    devices, in the version that most of them have."""

    workload_key: str
    kind: WorkloadKind
    # That version, and the newest Deploy of it.
    deployment_id: uuid.UUID
    artifact_id: uuid.UUID
    name: str
    version: str
    deployed_at: datetime
    # The group's devices that have the app, in any version and from any Deploy.
    devices: int
    # Of these: in another version.
    other_versions: int
    # Of these: installing, failed or unhealthy, stopped by a user, and running well. The rest reported nothing.
    pending: int
    problems: int
    stopped: int
    healthy: int
    # On the group's list of apps, and how many devices that could run it were never sent it.
    saved: bool = False
    missing: int = 0
    hub_app: str | None = None


class DesiredSoftwareItem(BaseModel):
    """What the agent should install for one workload."""

    workload_key: str
    kind: WorkloadKind
    # Identifies what to install, with ``revision``: a new Deploy is a new install.
    deployment_id: uuid.UUID
    artifact_name: str
    artifact_version: str
    # Set for uploaded files only: the agent downloads it and checks artifact_sha256.
    # Images are pulled by the reference and digest in ``spec``.
    artifact_id: uuid.UUID | None
    revision: int
    spec: dict[str, Any]
    # Signed manifest (docs/fleet/signed-updates.md): the device verifies ``signature``
    # with its pinned organization key ``key_id`` before downloading or applying.
    artifact_sha256: str | None = None
    key_id: str | None = None
    signature: str | None = None


class SoftwareReportItem(BaseModel):
    """Agent-reported status for one workload."""

    workload_key: str
    installed_deployment_id: uuid.UUID | None = None
    installed_version: str | None = Field(default=None, max_length=64)
    health: SoftwareHealth = SoftwareHealth.UNKNOWN
    sync_status: SoftwareSyncStatus | None = None
    progress_percent: int | None = Field(default=None, ge=0, le=100)
    last_error: str | None = Field(default=None, max_length=2000)
    # Added in v1 (additive): the user stopped it from the console.
    stopped_by_user: bool = False
    # Added in v1 (additive): the desired revision this report is about.
    revision: int | None = Field(default=None, ge=0)
    # Added in v1 (additive): where an install or an A/B OS update is (absent when none runs).
    phase: Literal["downloading", "installing", "rebooting", "verifying", "rolling_back"] | None = None
    # Added in v1 (additive): with a refusal of an older revision, the revision the device has
    # applied (it was enrolled again, or the server's database was restored).
    applied_revision: int | None = Field(default=None, ge=0, le=2**31 - 2)

    @field_validator("installed_version")
    @classmethod
    def _strip_version(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return value.strip() or None


class GroupAppState(enum.StrEnum):
    """How a device compares to one app on its group's list."""

    INSTALLED = "installed"
    OTHER_VERSION = "other_version"
    MISSING = "missing"
    # A phased or batched Deploy brings it; the device's turn has not come.
    QUEUED = "queued"
    # An install was tried and failed, and the device runs no version of it.
    FAILED = "failed"


class DeviceGroupAppStatus(BaseModel):
    """An app on the list of a device's group, and whether the device has it."""

    workload_key: str
    kind: WorkloadKind
    deployment_id: uuid.UUID
    name: str
    version: str
    hub_app: str | None = None
    state: GroupAppState
    # Why it cannot be installed on this device; None when it can.
    reason: str | None = None


class DeviceGroupApps(BaseModel):
    group_id: uuid.UUID
    group_name: str
    apps: list[DeviceGroupAppStatus]


class GroupAppAdd(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # A Deploy that a device of the group got: its version and settings go on the list.
    deployment_id: uuid.UUID


class GroupAppDevice(BaseModel):
    """A device of the group that does not have the app."""

    device_id: uuid.UUID
    device_name: str
    reason: str | None = None


class GroupAppInstall(BaseModel):
    model_config = ConfigDict(extra="forbid")

    device_ids: list[uuid.UUID] = Field(min_length=1, max_length=10_000)


class GroupAppInstallResponse(BaseModel):
    # One for each build: a version can be another artifact for another device type.
    deployment_ids: list[uuid.UUID]
    # Devices that got nothing, and why.
    skipped: list[GroupAppDevice]
