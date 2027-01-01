"""Deploy request and response schemas."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator

from app.artifacts.kinds import ArtifactSource
from app.deployments.kinds import WorkloadKind


class DeployTarget(BaseModel):
    device_ids: list[uuid.UUID] = Field(default_factory=list)
    group_ids: list[uuid.UUID] = Field(default_factory=list)
    device_type_ids: list[uuid.UUID] = Field(default_factory=list)

    @model_validator(mode="after")
    def _require_some_target(self) -> DeployTarget:
        if not self.device_ids and not self.group_ids and not self.device_type_ids:
            raise ValueError("Select at least one device, group, or device type")
        return self


class RolloutPhase(BaseModel):
    """One phase of a phased rollout: a cumulative share of deployable targets."""

    count: int | None = Field(default=None, ge=1)
    percent: int | None = Field(default=None, ge=1, le=100)
    # Soak time after the previous phase became terminal.
    delay_seconds: int | None = Field(default=None, ge=0, le=604_800)

    @model_validator(mode="after")
    def _exactly_one_size(self) -> RolloutPhase:
        if (self.count is None) == (self.percent is None):
            raise ValueError("each phase needs exactly one of count or percent")
        return self


# Only valid with strategy "phased".
_PHASED_FIELDS = ("phases", "max_concurrent", "failure_threshold_percent", "pending_timeout_seconds")


class DeployRollout(BaseModel):
    strategy: str = "immediate"
    batch_size: int | None = Field(default=None, ge=1, le=10_000)
    delay_seconds: int | None = Field(default=None, ge=0, le=86_400)
    phases: list[RolloutPhase] | None = Field(default=None, min_length=1, max_length=10)
    max_concurrent: int | None = Field(default=None, ge=1, le=10_000)
    failure_threshold_percent: int | None = Field(default=None, ge=0, le=100)
    pending_timeout_seconds: int | None = Field(default=None, ge=60, le=2_592_000)

    @model_validator(mode="after")
    def _validate_strategy(self) -> DeployRollout:
        strategy = (self.strategy or "immediate").strip().lower()
        if strategy not in {"immediate", "batched", "phased"}:
            raise ValueError("rollout.strategy must be 'immediate', 'batched' or 'phased'")
        self.strategy = strategy
        if strategy != "phased":
            for name in _PHASED_FIELDS:
                if getattr(self, name) is not None:
                    raise ValueError(f"rollout.{name} is only supported with strategy 'phased'")
        if strategy == "batched" and self.batch_size is None:
            raise ValueError("batched rollout requires batch_size")
        if strategy == "immediate":
            self.batch_size = None
            self.delay_seconds = None
        if strategy == "phased":
            self._validate_phases()
        return self

    def _validate_phases(self) -> None:
        if self.batch_size is not None or self.delay_seconds is not None:
            raise ValueError("phased rollout uses phases; batch_size and delay_seconds are not allowed")
        if not self.phases:
            raise ValueError("phased rollout requires phases")
        if self.phases[0].delay_seconds is not None:
            raise ValueError("the first phase cannot have delay_seconds")
        if self.phases[-1].percent != 100:
            raise ValueError("the last phase must be percent 100")
        for field_name in ("count", "percent"):
            values = [getattr(phase, field_name) for phase in self.phases if getattr(phase, field_name) is not None]
            if any(later <= earlier for earlier, later in zip(values, values[1:], strict=False)):
                raise ValueError(f"phase {field_name} values must be strictly increasing")

    def to_record(self) -> dict[str, Any]:
        """What is stored on deployments.rollout; immediate and batched keep their old shape."""
        record = self.model_dump()
        if self.strategy != "phased":
            for name in _PHASED_FIELDS:
                record.pop(name)
        return record


class EndpointSpec(BaseModel):
    # Empty: the address the app already has on a device, else the suggested
    # <app>-<public ID>.<apps domain>. For several devices, {public_id} (each device's public ID) makes
    # one address per device: "shop-{public_id}.example.com".
    hostname: str | None = Field(default=None, max_length=255)
    port: int = Field(ge=1, le=65535)
    protocol: str = "http"

    @field_validator("hostname")
    @classmethod
    def _hostname(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return value.strip().lower() or None

    @field_validator("protocol")
    @classmethod
    def _protocol(cls, value: str) -> str:
        protocol = value.strip().lower()
        if protocol not in {"http", "https"}:
            raise ValueError("protocol must be http or https")
        return protocol


def _one_line(values: dict[str, SecretStr]) -> dict[str, SecretStr]:
    """Devices pass the environment as lines."""
    for name, value in values.items():
        if any(char in value.get_secret_value() for char in "\n\r\0"):
            raise ValueError(f"the value of {name} contains a line break")
    return values


class DeploymentCreate(BaseModel):
    """Deploy an artifact version to devices.

    ``overrides`` are settings on top of the artifact's install defaults (same fields as its
    spec: ports, env, volumes, resources, command, health check, container or project name, ...).
    What the software is (image, digest, file) comes from the artifact and cannot be overridden.
    ``secrets`` are environment values stored encrypted; their names go into ``secret_env``.
    """

    artifact_id: uuid.UUID
    target: DeployTarget
    rollout: DeployRollout = Field(default_factory=DeployRollout)
    name: str | None = Field(default=None, max_length=255)
    overrides: dict[str, Any] = Field(default_factory=dict)
    secrets: dict[str, SecretStr] = Field(default_factory=dict, max_length=100)
    # Reuse the secret values stored with that Deploy ("Deploy again"); ``secrets`` add or replace.
    secrets_from_deployment_id: uuid.UUID | None = None
    # Names of those that are not taken over.
    drop_secrets: list[str] = Field(default_factory=list, max_length=100)
    endpoint: EndpointSpec | None = None
    # Reinstall on devices that already run this artifact with these settings, instead of skipping them.
    force: bool = False
    # Put the app on the list of each group in ``target.group_ids``, so a device that joins one later
    # shows what it does not have. The list installs nothing by itself.
    save_to_groups: bool = True

    _lines = field_validator("secrets")(_one_line)

    @field_validator("name")
    @classmethod
    def _strip_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return value.strip() or None


class ArtifactBrief(BaseModel):
    """The artifact version a Deploy installs."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    version: str
    kind: str
    source: ArtifactSource = ArtifactSource.FILE
    image_ref: str | None = None


class DeploymentDeviceResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    deployment_id: uuid.UUID
    device_id: uuid.UUID
    device_name: str | None = None
    status: str
    progress_percent: int | None = None
    # Runtime health from the agent (healthy / unhealthy / unknown); separate from install status.
    health: str | None = None
    reported_at: datetime | None = None
    # When desired software was written for this device; null while queued or skipped.
    activated_at: datetime | None = None
    # Device.last_seen_at, so the console can tell "waiting for device" from "installing".
    device_last_seen_at: datetime | None = None
    # URL state, only when this Deploy created an endpoint for the device.
    endpoint_availability: str | None = None
    # The Deploy this device ran before; a rollback goes back to it.
    previous_deployment_id: uuid.UUID | None
    last_error: str | None
    # After an Uninstall: its device action's state (pending, sent, done, failed) and error.
    uninstall_state: str | None = None
    uninstall_error: str | None = None
    created_at: datetime
    updated_at: datetime


class DeploymentCounts(BaseModel):
    pending: int = 0
    queued: int = 0
    updating: int = 0
    succeeded: int = 0
    failed: int = 0
    cancelled: int = 0
    skipped: int = 0
    timed_out: int = 0
    total: int = 0


class RollbackSkippedDevice(BaseModel):
    device_id: uuid.UUID
    device_name: str
    reason: str


class RollbackFailedGroup(BaseModel):
    """A rollback group whose Deploy could not be created after earlier groups were."""

    previous_deployment_id: uuid.UUID
    device_ids: list[uuid.UUID]
    code: str
    message: str


class RollbackResponse(BaseModel):
    """Rollback returns each device to its own previous Deploy (artifact version and settings).

    Devices that ran different previous Deploys get one new Deploy per previous one; devices with
    no previous Deploy (a first install) are left alone and listed in ``skipped``. Each group's
    Deploy is committed on its own, so when a later group fails after an earlier one was
    created, the request still succeeds and lists that group in ``failed``.
    """

    deployments: list[DeploymentResponse]
    skipped: list[RollbackSkippedDevice] = Field(default_factory=list)
    failed: list[RollbackFailedGroup] = Field(default_factory=list)


class PreviousVersion(BaseModel):
    """What devices of a Deploy ran before it: a rollback of this Deploy goes back to these."""

    deployment_id: uuid.UUID
    name: str
    version: str
    devices: int


class DeploymentResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    organization_id: uuid.UUID
    artifact_id: uuid.UUID
    artifact: ArtifactBrief | None = None
    kind: WorkloadKind
    workload_key: str
    # The settings devices install with; secret values are never in it (only their names).
    spec: dict[str, Any]
    overrides: dict[str, Any] = Field(default_factory=dict)
    name: str | None
    target: dict[str, Any]
    rollout: dict[str, Any]
    status: str
    provider: str = "native"
    provider_ref: str | None = None
    counts: DeploymentCounts = Field(default_factory=DeploymentCounts)
    created_by_user_id: uuid.UUID | None
    rollback_of_deployment_id: uuid.UUID | None
    # A rollback Deploy was made from this one; resume and retry are refused then.
    rolled_back: bool = False
    # A device that received this Deploy ran something before it, so a rollback has a target.
    # False for a first install: there is nothing to go back to.
    has_previous: bool = False
    # The versions this Deploy replaced, most devices first (a first install has none).
    previous: list[PreviousVersion] = Field(default_factory=list)
    # Names of the secret values stored with this Deploy (never the values).
    secret_names: list[str] = Field(default_factory=list)
    # When an Uninstall was ordered for this Deploy; rollback and retry are refused after.
    uninstalled_at: datetime | None = None
    created_at: datetime
    updated_at: datetime
    devices: list[DeploymentDeviceResponse] | None = None


class DeployedVersion(BaseModel):
    """What a device runs now for the workload: the Deploy and its artifact version."""

    deployment_id: uuid.UUID
    artifact_id: uuid.UUID
    name: str
    version: str


class PreviewDevice(BaseModel):
    device_id: uuid.UUID
    device_name: str
    # install: the device gets this Deploy; skip: it is left as is (reason says why).
    action: Literal["install", "skip"]
    reason: str | None = None
    current: DeployedVersion | None = None
    # The public address this device gets, when the Deploy publishes the app.
    public_hostname: str | None = None


class PreviewCounts(BaseModel):
    install: int = 0
    skip: int = 0
    total: int = 0


class DeploymentPreview(BaseModel):
    """What ``POST /deployments`` with the same body would do, without doing it.

    Refusals (port conflicts, a workload of another kind, an artifact that cannot be deployed)
    are returned as the same errors the create would return.
    """

    artifact: ArtifactBrief
    kind: WorkloadKind
    workload_key: str
    # The settings devices would install with (artifact defaults + overrides, image pinned).
    spec: dict[str, Any]
    overrides: dict[str, Any] = Field(default_factory=dict)
    devices: list[PreviewDevice]
    counts: PreviewCounts


class UninstallRequest(BaseModel):
    # Also delete the workload's volumes (a stack's database, say). Cannot be undone.
    delete_data: bool = False
    # The devices the operator confirmed (the preview's list). When set, the order goes to these
    # only, and a device that runs the Deploy now but is not listed refuses it (409): look again.
    device_ids: list[uuid.UUID] | None = None


class UninstallDevice(BaseModel):
    device_id: uuid.UUID
    device_name: str
    # Skipped devices only: why it is left alone.
    reason: str | None = None


class UninstallPreview(BaseModel):
    """Which devices ``POST …/uninstall`` would remove the software from, without doing it."""

    devices: list[UninstallDevice]
    skipped: list[UninstallDevice] = Field(default_factory=list)
    # Why it cannot run now (still in progress, not installed by MeteorCloud's agent), or null.
    blocked_code: str | None = None
    blocked_reason: str | None = None


class UninstallResponse(BaseModel):
    """Devices that got an uninstall order (each removes the software when it is online)."""

    devices: list[UninstallDevice]
    skipped: list[UninstallDevice] = Field(default_factory=list)


class RollbackPreviewGroup(BaseModel):
    previous_deployment_id: uuid.UUID
    artifact: ArtifactBrief | None
    device_ids: list[uuid.UUID]
    device_names: list[str]


class RollbackPreview(BaseModel):
    """Where ``POST …/rollback`` would send each device, without doing it."""

    groups: list[RollbackPreviewGroup]
    skipped: list[RollbackSkippedDevice] = Field(default_factory=list)
    # Why rollback is not possible now (in progress, nothing to go back to), or null.
    blocked_code: str | None = None
    blocked_reason: str | None = None
