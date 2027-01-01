"""Run an app: an image becomes an artifact version, deployed to one device, in one request.

An image of the organization's registry uses the artifact its push made; a public image gets an
``external_image`` artifact (reused when the same image is run again). The app's settings
(ports, env, ...) are the Deploy's overrides, so the artifact stays the plain image.
"""

from __future__ import annotations

import re
import uuid
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.artifacts.app_page import carried_page
from app.artifacts.image_digest import DigestResolutionError, parse_reference, resolve_image_digest
from app.artifacts.kinds import ArtifactKind, ArtifactSource, check_binds, check_devices
from app.artifacts.models import Artifact
from app.artifacts.registry_images import sync_registry_artifact
from app.artifacts.schemas import valid_version
from app.core.config import get_settings
from app.core.exceptions import ConflictError, NotFoundError, ValidationAppError
from app.deployments.kinds import DockerResources, HealthCheck, WorkloadKind, docker_host_ports
from app.deployments.models import Deployment
from app.deployments.schemas import (
    DeploymentCreate,
    DeploymentResponse,
    DeployTarget,
    EndpointSpec,
)
from app.deployments.secrets import DeploymentSecrets
from app.deployments.service import DeploymentService
from app.deployments.software_models import DeviceSoftware, SoftwareSyncStatus
from app.devices.models import Device
from app.identity.models import User
from app.registry.images import REGISTRY_NAME, RegistryImages
from app.registry.models import ContainerImage
from app.tenancy.models import OrganizationMembership

_NAME_RE = re.compile(r"[a-z0-9](?:[a-z0-9_.-]{0,61}[a-z0-9])?")
# Settings of a container that are the Deploy's own (everything but the image).
_SETTINGS = (
    "container_name",
    "ports",
    "env",
    "command",
    "volumes",
    "resources",
    "health_check",
    "devices",
    "binds",
    "privileged",
)


def _one_line(values: dict[str, Any]) -> dict[str, Any]:
    """Devices pass the environment as lines."""
    for name, value in values.items():
        text = value.get_secret_value() if isinstance(value, SecretStr) else value
        if text is not None and any(char in text for char in "\n\r\0"):
            raise ValueError(f"the value of {name} contains a line break")
    return values


def _devices(value: list[str] | None) -> list[str] | None:
    return None if value is None else check_devices(value)


def _binds(value: list[str] | None) -> list[str] | None:
    return None if value is None else check_binds(value)


class AppEndpoint(BaseModel):
    # A misspelled setting must not be dropped silently.
    model_config = ConfigDict(extra="forbid")

    # Empty: the suggested address.
    hostname: str | None = Field(default=None, max_length=255)
    # Empty: the first published port.
    port: int | None = Field(default=None, ge=1, le=65535)


class AppRunRequest(BaseModel):
    # A misspelled setting must not be dropped silently.
    model_config = ConfigDict(extra="forbid")

    image: str = Field(min_length=1, max_length=512)
    # "meteorcloud": the organization's own registry. null: a public image.
    registry: Literal["meteorcloud"] | None = "meteorcloud"
    # Empty: the last part of the image's name.
    name: str | None = Field(default=None, max_length=63)
    ports: list[str] = Field(default_factory=lambda: ["8080:8080"], max_length=20)
    env: dict[str, str] = Field(default_factory=dict, max_length=100)
    command: str | None = Field(default=None, max_length=1024)
    health_check: HealthCheck | None = None
    volumes: list[str] = Field(default_factory=list, max_length=20)
    resources: DockerResources | None = None
    # Host access (as a stack service has it); the device's type must allow each of them.
    # "/dev/video0" or "/dev/ttyUSB0:/dev/ttyACM0:rw".
    devices: list[str] = Field(default_factory=list, max_length=20)
    # "/run/udev:/run/udev:ro": paths on the device. Volumes stay named volumes.
    binds: list[str] = Field(default_factory=list, max_length=20)
    privileged: bool = False
    # Stored encrypted with the Deploy; only the names are in its settings.
    secret_env: dict[str, SecretStr] = Field(default_factory=dict, max_length=100)
    endpoint: AppEndpoint | None = None

    _lines = field_validator("env", "secret_env")(_one_line)
    _check_devices = field_validator("devices")(_devices)
    _check_binds = field_validator("binds")(_binds)

    @model_validator(mode="after")
    def _no_name_twice(self) -> AppRunRequest:
        both = set(self.env) & set(self.secret_env)
        if both:
            raise ValueError(f"{', '.join(sorted(both))} is in env and in secret_env")
        return self

    @field_validator("name")
    @classmethod
    def _valid_name(cls, value: str | None) -> str | None:
        value = (value or "").strip().lower()
        if not value:
            return None
        if not _NAME_RE.fullmatch(value):
            raise ValueError("use lowercase letters, digits, '.', '-' and '_'")
        return value


class AppRedeployRequest(BaseModel):
    """What to change; everything left out stays as it is."""

    model_config = ConfigDict(extra="forbid")

    image: str | None = Field(default=None, min_length=1, max_length=512)
    ports: list[str] | None = Field(default=None, max_length=20)
    env: dict[str, str] | None = Field(default=None, max_length=100)
    command: str | None = Field(default=None, max_length=1024)
    volumes: list[str] | None = Field(default=None, max_length=20)
    resources: DockerResources | None = None
    devices: list[str] | None = Field(default=None, max_length=20)
    binds: list[str] | None = Field(default=None, max_length=20)
    privileged: bool | None = None
    # Values to set; null removes one. Others keep their value.
    secret_env: dict[str, SecretStr | None] = Field(default_factory=dict, max_length=100)

    _lines = field_validator("secret_env")(_one_line)
    _check_devices = field_validator("devices")(_devices)
    _check_binds = field_validator("binds")(_binds)

    @field_validator("env")
    @classmethod
    def _env_lines(cls, value: dict[str, str] | None) -> dict[str, str] | None:
        return value and _one_line(value)


class AppResponse(BaseModel):
    workload_key: str
    deployment_id: uuid.UUID
    artifact_id: uuid.UUID
    artifact_name: str
    artifact_version: str
    # Names, not values, for secret_env.
    spec: dict[str, Any]
    health: str
    sync_status: str
    # For images of the organization's registry: short name and tag.
    repository: str | None = None
    tag: str | None = None
    # The tag points to another image than the one deployed.
    tag_moved: bool = False
    # A tag of the repository pushed after the deployed one.
    newer_tag: str | None = None


class AppRunResponse(BaseModel):
    workload_key: str
    artifact_id: uuid.UUID
    deployment: DeploymentResponse


def _default_name(image: str) -> str:
    last = image.partition("@")[0].rsplit("/", 1)[-1].partition(":")[0]
    name = re.sub(r"[^a-z0-9_.-]+", "-", last.lower()).strip("-_.")[:63].strip("-_.")
    if not name:
        raise ValidationAppError("invalid_image_reference", f"Not an image reference: {image!r}.")
    return name


def _active(row: DeviceSoftware) -> bool:
    return row.desired_deployment_id is not None and row.sync_status != SoftwareSyncStatus.CANCELLED.value


class AppService:
    def __init__(self, deployments: DeploymentService) -> None:
        self.session = deployments.session
        self.deployments = deployments
        self.settings = get_settings()

    def run(
        self, *, actor: User, organization_id: uuid.UUID, device_id: uuid.UUID, payload: AppRunRequest
    ) -> AppRunResponse:
        membership, device = self._authorize(actor, organization_id, device_id, "deployment.create")
        if payload.endpoint is not None:
            self.deployments.authz.require(membership, "endpoint.create")

        name = payload.name or _default_name(payload.image)
        existing = self.deployments.software_rows.get_by_workload(device_id=device.id, workload_key=name)
        if existing is not None and _active(existing):
            raise ConflictError("app_exists", f"This device already runs an app named {name}. Choose another name.")

        overrides = {
            "container_name": name,
            "ports": payload.ports,
            "env": payload.env,
            "command": payload.command,
            "volumes": payload.volumes,
            "resources": payload.resources.model_dump() if payload.resources else None,
            "health_check": payload.health_check.model_dump() if payload.health_check else None,
            "devices": payload.devices,
            "binds": payload.binds,
            "privileged": payload.privileged,
        }
        return self._deploy(
            actor=actor,
            membership=membership,
            device=device,
            image=payload.image.strip(),
            registry=payload.registry,
            overrides={key: value for key, value in overrides.items() if value is not None},
            secrets={key: value.get_secret_value() for key, value in payload.secret_env.items()},
            endpoint=payload.endpoint,
            title="Run",
        )

    def redeploy(
        self,
        *,
        actor: User,
        organization_id: uuid.UUID,
        device_id: uuid.UUID,
        workload_key: str,
        payload: AppRedeployRequest,
    ) -> AppRunResponse:
        """Deploy the app again with some changes: another image, other settings or secrets."""
        membership, device = self._authorize(actor, organization_id, device_id, "deployment.create")
        current, artifact = self._current(device, workload_key)
        changes = payload.model_dump(exclude_unset=True, exclude={"secret_env", "image"})
        overrides = {key: current.spec.get(key) for key in _SETTINGS if current.spec.get(key) is not None}
        overrides.update(changes)
        overrides["container_name"] = workload_key
        overrides = {key: value for key, value in overrides.items() if value is not None}
        secrets = DeploymentSecrets(self.session, self.settings).values(current.id)
        for key, value in payload.secret_env.items():
            if value is None:
                secrets.pop(key, None)
            else:
                secrets[key] = value.get_secret_value()
                overrides["env"] = {k: v for k, v in (overrides.get("env") or {}).items() if k != key}
        clash = set(secrets) & set(overrides.get("env") or {})
        if clash:
            raise ValidationAppError("invalid_deploy_spec", f"{', '.join(sorted(clash))} is a secret variable.")
        if payload.image is not None:
            image, registry = payload.image.strip(), current.spec.get("registry")
        else:
            # The same image again: "web:latest" in our registry means what it is now.
            image, registry = self._image_of(artifact)
        return self._deploy(
            actor=actor,
            membership=membership,
            device=device,
            image=image,
            registry=registry,
            overrides=overrides,
            secrets=secrets,
            endpoint=None,
            title="Redeploy",
        )

    def list_apps(self, *, actor: User, organization_id: uuid.UUID, device_id: uuid.UUID) -> list[AppResponse]:
        _, device = self._authorize(actor, organization_id, device_id, "device.read")
        apps = []
        for row in self.deployments.software_rows.list_for_device(device_id=device.id):
            if row.kind != WorkloadKind.DOCKER.value or not _active(row):
                continue
            deployment = self.session.get(Deployment, row.desired_deployment_id)
            artifact = self.session.get(Artifact, deployment.artifact_id) if deployment is not None else None
            if deployment is None or artifact is None:
                continue
            app = AppResponse(
                workload_key=row.workload_key,
                deployment_id=deployment.id,
                artifact_id=artifact.id,
                artifact_name=artifact.name,
                artifact_version=artifact.version,
                spec=deployment.spec,
                health=row.health,
                sync_status=row.sync_status,
            )
            self._add_updates(organization_id, app)
            apps.append(app)
        return apps

    def _add_updates(self, organization_id: uuid.UUID, app: AppResponse) -> None:
        if app.spec.get("registry") != REGISTRY_NAME:
            return
        full, _, app.tag = str(app.spec.get("image")).rpartition(":")
        app.repository = full.split("/", 2)[-1]
        images = self.session.scalars(
            select(ContainerImage)
            .where(ContainerImage.organization_id == organization_id, ContainerImage.repository == app.repository)
            .order_by(ContainerImage.pushed_at.desc())
        ).all()
        current = next((image for image in images if image.tag == app.tag), None)
        digest = app.spec.get("image_digest")
        app.tag_moved = current is not None and current.digest != digest
        if images and images[0].tag != app.tag and images[0].digest != digest:
            if current is None or images[0].pushed_at > current.pushed_at:
                app.newer_tag = images[0].tag

    def _authorize(
        self, actor: User, organization_id: uuid.UUID, device_id: uuid.UUID, permission: str
    ) -> tuple[OrganizationMembership, Device]:
        authz = self.deployments.authz
        membership = authz.require_membership(user_id=actor.id, organization_id=organization_id)
        device = self.deployments.devices.get(organization_id=organization_id, device_id=device_id)
        if device is None:
            raise NotFoundError("device_not_found", "Device was not found.")
        authz.require(membership, permission, device_group_id=device.device_group_id)
        return membership, device

    def _current(self, device: Device, workload_key: str) -> tuple[Deployment, Artifact]:
        row = self.deployments.software_rows.get_by_workload(device_id=device.id, workload_key=workload_key)
        deployment = (
            self.session.get(Deployment, row.desired_deployment_id) if row is not None and _active(row) else None
        )
        artifact = self.session.get(Artifact, deployment.artifact_id) if deployment is not None else None
        if deployment is None or artifact is None or deployment.kind != WorkloadKind.DOCKER.value:
            raise NotFoundError("app_not_found", "This device runs no such app.")
        if artifact.source == ArtifactSource.FILE:
            raise ValidationAppError("app_not_editable", "An app from an uploaded file is changed with a deploy.")
        return deployment, artifact

    @staticmethod
    def _image_of(artifact: Artifact) -> tuple[str, str | None]:
        if artifact.source == ArtifactSource.REGISTRY_IMAGE:
            return str(artifact.image_ref), REGISTRY_NAME
        return str(artifact.image_ref), None

    # --- the image's artifact ---------------------------------------------

    def _image_artifact(self, *, actor: User, organization_id: uuid.UUID, image: str, registry: str | None) -> Artifact:
        """The artifact version for this image, made when there is none yet. Only flushes."""
        self.deployments.artifacts.lock_names(organization_id=organization_id)
        if registry == REGISTRY_NAME:
            return self._registry_artifact(actor, organization_id, image)
        return self._external_artifact(actor, organization_id, image)

    def _registry_artifact(self, actor: User, organization_id: uuid.UUID, image: str) -> Artifact:
        images = RegistryImages(self.session)
        pinned = images.pin(organization_id, {"image": image}, None)
        full, digest = str(pinned["image"]), str(pinned["image_digest"])
        prefix, _, tag = full.rpartition(":")
        repository = prefix.split("/", 2)[-1]
        stored = self.session.scalar(
            select(ContainerImage).where(
                ContainerImage.organization_id == organization_id,
                ContainerImage.repository == repository,
                ContainerImage.tag == tag,
            )
        )
        artifact = sync_registry_artifact(
            self.session,
            organization_id=organization_id,
            repository=repository,
            tag=tag,
            image_ref=full,
            digest=digest,
            size_bytes=stored.size_bytes if stored is not None and stored.digest == digest else 0,
            platforms=list(stored.platforms or []) if stored is not None and stored.digest == digest else [],
            created_by_user_id=actor.id,
        )
        if artifact is None:
            raise ValidationAppError("invalid_version", f"The tag {tag!r} cannot be an artifact version; push another.")
        return artifact

    def _external_artifact(self, actor: User, organization_id: uuid.UUID, image: str) -> Artifact:
        try:
            reference = parse_reference(image)
        except DigestResolutionError as exc:
            raise ValidationAppError("invalid_image_reference", str(exc)) from exc
        image_ref = f"{reference.name}:{reference.tag}"
        digest = reference.digest
        if digest is None and self.settings.release_resolve_image_digests:
            try:
                digest = resolve_image_digest(image_ref)
            except DigestResolutionError as exc:
                if self.settings.release_require_image_digests:
                    raise ValidationAppError(
                        "image_digest_unresolved", f"Could not pin {image_ref} to a digest: {exc}"
                    ) from exc
        name = reference.repository.removeprefix("library/")[:120]
        same_name = self.session.scalars(
            select(Artifact).where(
                Artifact.organization_id == organization_id,
                Artifact.kind == ArtifactKind.DOCKER,
                func.lower(Artifact.name) == name.lower(),
            )
        ).all()
        for artifact in same_name:
            if (
                artifact.source == ArtifactSource.EXTERNAL_IMAGE
                and artifact.image_ref == image_ref
                and artifact.image_digest == digest
            ):
                return artifact
        taken = {artifact.version.lower() for artifact in same_name}
        base = reference.tag if valid_version(reference.tag) else "latest"
        version, number = base, 1
        while version.lower() in taken:
            number += 1
            version = f"{base[:60]}-{number}"
        artifact = Artifact(
            organization_id=organization_id,
            name=name,
            version=version,
            kind=ArtifactKind.DOCKER,
            source=ArtifactSource.EXTERNAL_IMAGE,
            image_ref=image_ref,
            image_digest=digest,
            size_bytes=0,
            platforms=[],
            metadata_={},
            app_page=carried_page(self.session, organization_id, ArtifactKind.DOCKER, name, None),
            created_by_user_id=actor.id,
        )
        self.session.add(artifact)
        self.session.flush()
        self.deployments.audit.record(
            actor=actor,
            organization_id=organization_id,
            action="artifact.create",
            resource_type="artifact",
            resource_id=artifact.id,
            metadata={"name": name, "version": version, "image_ref": image_ref, "image_digest": digest},
        )
        return artifact

    def _deploy(
        self,
        *,
        actor: User,
        membership: OrganizationMembership,
        device: Device,
        image: str,
        registry: str | None,
        overrides: dict[str, Any],
        secrets: dict[str, str],
        endpoint: AppEndpoint | None,
        title: str,
    ) -> AppRunResponse:
        organization_id, name = membership.organization_id, overrides["container_name"]
        # Nothing is committed until the Deploy is: a refused Deploy leaves no artifact behind.
        try:
            artifact = self._image_artifact(
                actor=actor, organization_id=organization_id, image=image, registry=registry
            )
            deployment = self.deployments.create_deployment(
                actor=actor,
                organization_id=organization_id,
                payload=DeploymentCreate(
                    artifact_id=artifact.id,
                    target=DeployTarget(device_ids=[device.id]),
                    name=f"{title} {name} on {device.name}"[:255],
                    overrides=overrides,
                    endpoint=self._endpoint(endpoint, overrides),
                ),
                secret_values=secrets,
            )
        except IntegrityError as exc:
            self.session.rollback()
            raise ConflictError("app_run_conflict", "Someone else started this app just now. Try again.") from exc
        except Exception:
            self.session.rollback()
            raise
        return AppRunResponse(workload_key=name, artifact_id=artifact.id, deployment=deployment)

    @staticmethod
    def _endpoint(endpoint: AppEndpoint | None, overrides: dict[str, Any]) -> EndpointSpec | None:
        if endpoint is None:
            return None
        port = endpoint.port
        if port is None:
            published = [b.port for b in docker_host_ports(overrides) if b.protocol == "tcp"]
            if not published:
                raise ValidationAppError("endpoint_port_mismatch", "A public URL needs a published port.")
            port = published[0]
        return EndpointSpec(hostname=endpoint.hostname, port=port)
