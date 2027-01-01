"""Images of the organization's own registry in deploys: names, digests, platforms, device pulls."""

from __future__ import annotations

import logging
import re
import uuid
from collections.abc import Callable
from typing import Any

import jwt
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.artifacts.kinds import OS_WORKLOAD_KEY
from app.core.config import Settings, get_settings
from app.core.exceptions import AppError, ForbiddenError, NotFoundError, ValidationAppError
from app.deployments.models import Deployment
from app.deployments.software_models import DeviceSoftware, SoftwareSyncStatus
from app.devices.models import Device
from app.ports.registry import ContainerRegistry, RegistryUnavailableError
from app.registry.access import sign_pull_password, verify_pull_password
from app.registry.catalog import pin_tag, registry_client
from app.registry.models import HUB_NAMESPACE, ContainerImage, RegistryNamespace
from app.registry.schemas import PULL_PASSWORD_SECONDS, REFERENCE_RE, AgentPullTokenResponse
from app.registry.service import hub_namespace_free, namespace_for
from app.tenancy.models import Organization

logger = logging.getLogger(__name__)

REGISTRY_NAME = "meteorcloud"
PULL_USERNAME = "device"

# What devices report (uname -m, or Go's names) -> the architecture in an image.
_ARCHITECTURES = {
    "x86_64": "amd64",
    "amd64": "amd64",
    "aarch64": "arm64",
    "arm64": "arm64",
    "armv8l": "arm",
    "armv7l": "arm",
    "armv7": "arm",
    "armhf": "arm",
    "armv6l": "arm",
    "armv6": "arm",
    "arm": "arm",
    "i386": "386",
    "i686": "386",
    "x86": "386",
    "riscv64": "riscv64",
}
# 64-bit CPUs also run these.
_ALSO_RUNS = {"amd64": {"386"}, "arm64": {"arm"}}
# The newest 32-bit ARM version the CPU runs, where its name says so. It runs the older ones too.
_ARM_VERSIONS = {"armv6": 6, "armv6l": 6, "armv7": 7, "armv7l": 7}


def image_architecture(device_architecture: str | None) -> str | None:
    return _ARCHITECTURES.get((device_architecture or "").strip().lower())


def registry_images(spec: dict[str, Any]) -> list[tuple[str, str]]:
    """Full name and digest of the images of a workload that are in our registry."""
    if spec.get("registry_images"):  # Compose
        return [(image, digest) for image, _, digest in (str(e).partition("@") for e in spec["registry_images"])]
    if spec.get("registry") == REGISTRY_NAME and spec.get("image_digest"):
        return [(str(spec.get("image")), str(spec["image_digest"]))]
    return []


def _runs(platform: dict[str, Any], device_architecture: str | None) -> bool:
    architecture = image_architecture(device_architecture) or ""
    if platform["architecture"] not in {architecture} | _ALSO_RUNS.get(architecture, set()):
        return False
    newest = _ARM_VERSIONS.get((device_architecture or "").strip().lower())
    variant = re.fullmatch(r"v([0-9])", platform.get("variant") or "")
    return newest is None or variant is None or int(variant[1]) <= newest


class RegistryImages:
    def __init__(
        self, session: Session, settings: Settings | None = None, registry: ContainerRegistry | None = None
    ) -> None:
        self.session = session
        self.settings = settings or get_settings()
        self.registry = registry or registry_client(session, self.settings)

    # --- deploys ------------------------------------------------------------

    def pin(self, organization_id: uuid.UUID, spec: dict[str, Any], previous: dict[str, Any] | None) -> dict[str, Any]:
        """Full image name plus the digest devices pull. ``image`` is ``web:1.0`` or the full name."""
        kept = None
        if previous and previous.get("registry") == REGISTRY_NAME:
            kept = {str(previous.get("image")): str(previous.get("image_digest"))}
        image, digest = self._resolve(organization_id, str(spec.get("image") or ""), spec.get("image_digest"), kept)
        return {**spec, "image": image, "image_digest": digest}

    def pin_all(
        self, organization_id: uuid.UUID, spec: dict[str, Any], previous: dict[str, Any] | None
    ) -> dict[str, Any]:
        """The same for a Compose workload's ``registry_images``: ``full/name:tag@sha256:…``."""
        kept = dict(entry.split("@", 1) for entry in (previous or {}).get("registry_images") or [])
        pinned: dict[str, str] = {}
        for entry in spec["registry_images"]:
            image, digest = self._resolve(organization_id, entry, None, kept, allow_hub=True)
            if pinned.setdefault(image, digest) != digest:
                raise ValidationAppError("invalid_deploy_spec", f"{image} is listed with two digests.")
        return {**spec, "registry_images": [f"{image}@{digest}" for image, digest in sorted(pinned.items())]}

    def pin_image(
        self,
        organization_id: uuid.UUID,
        name: str,
        given_digest: str | None = None,
        reaches: Callable[[str], bool] | None = None,
    ) -> tuple[str, str]:
        """Full name (``host/namespace/repo:tag``) and digest of one of the organization's images.

        ValidationAppError when it is not the organization's or not in the registry, ForbiddenError
        (``image_not_allowed``) when ``reaches`` refuses its repository, AppError (503) when the
        registry cannot be reached. The image is kept from garbage collection.
        """
        return self._resolve(organization_id, name, given_digest, None, reaches)

    def _resolve(
        self,
        organization_id: uuid.UUID,
        name: str,
        given_digest: str | None,
        kept: dict[str, str] | None,
        reaches: Callable[[str], bool] | None = None,
        allow_hub: bool = False,
    ) -> tuple[str, str]:
        if self.registry is None:
            raise ValidationAppError("registry_disabled", "The container registry is not enabled on this platform.")
        name = name.strip()
        namespace = namespace_for(self.session, self.session.get(Organization, organization_id))
        hub_prefix = f"{self.settings.registry_public_host}/{HUB_NAMESPACE}/"
        # Compose workloads only for now: a single-image app names its artifact by the bare repository.
        hub = (
            allow_hub
            and name.startswith(hub_prefix)
            and namespace != HUB_NAMESPACE
            and hub_namespace_free(self.session)
        )
        if hub:
            # A MeteorHub image (by its full name): every organization may deploy it.
            namespace = HUB_NAMESPACE
        prefix = f"{self.settings.registry_public_host}/{namespace}/"
        match = REFERENCE_RE.fullmatch(name.removeprefix(prefix))
        if match is None or name.startswith(f"{self.settings.registry_public_host}/") != name.startswith(prefix):
            raise ValidationAppError(
                "invalid_deploy_spec",
                f"{name!r} is not an image of this organization. Use a name such as web:1.0.",
            )
        repository, tag, digest = match["repository"], match["tag"] or "latest", match["digest"]
        # Before anything is written to the registry (the hidden pin tag).
        if reaches is not None and not hub and not reaches(repository):
            raise ForbiddenError(
                "image_not_allowed", f"This registry token cannot use {repository} (outside its repositories)."
            )
        image = f"{prefix}{repository}:{tag}"
        if kept and image in kept and not digest and given_digest in (None, kept[image]):
            return image, kept[image]
        wanted = digest or given_digest or tag
        try:
            resolved = self.registry.digest(f"{namespace}/{repository}", wanted)
        except RegistryUnavailableError as exc:
            raise AppError("registry_unavailable", str(exc), status_code=503) from exc
        if resolved is None:
            where = "MeteorHub's" if hub else "this organization's"
            raise ValidationAppError("image_not_found", f"{repository}:{tag} is not in {where} registry.")
        if not hub:
            # Hub images get no pin tag: no organization's clean-up would ever remove it, and
            # platform admins keep the tags MeteorHub apps use.
            self._keep(f"{namespace}/{repository}", resolved)
        return image, resolved

    def _keep(self, repository: str, digest: str) -> None:
        """A hidden tag, so garbage collection keeps the image when its own tag moves or is deleted."""
        try:
            self.registry.tag(repository, digest, pin_tag(digest))
        except RegistryUnavailableError as exc:
            raise AppError("registry_unavailable", str(exc), status_code=503) from exc

    def platforms(self, organization_id: uuid.UUID, spec: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
        """What each of the workload's images in our registry is built for; empty when nobody knows."""
        return {image: self._platforms(organization_id, image, digest) for image, digest in registry_images(spec)}

    def _platforms(self, organization_id: uuid.UUID, image: str, digest: str) -> list[dict[str, Any]]:
        platforms = self.session.scalar(
            select(ContainerImage.platforms)
            .where(ContainerImage.organization_id == organization_id, ContainerImage.digest == digest)
            .limit(1)
        )
        if platforms is not None:
            return platforms
        # Its tag moved or was deleted since the Deploy: the catalog only lists current tags.
        repository = image.removeprefix(f"{self.settings.registry_public_host}/")
        name = repository.partition("/")[0]
        owner = self.session.get(RegistryNamespace, name)
        readable = (owner is not None and owner.organization_id == organization_id) or (
            owner is None and name == HUB_NAMESPACE
        )
        if self.registry is None or not readable:
            return []
        try:
            manifest = self.registry.manifest(repository.rpartition(":")[0], digest)
        except RegistryUnavailableError as exc:
            logger.warning("Could not read the platforms of %s: %s", repository, exc)
            return []
        if manifest is None:
            return []
        return [{"os": p.os, "architecture": p.architecture, "variant": p.variant} for p in manifest.platforms]

    @staticmethod
    def platform_mismatch(platforms: dict[str, list[dict[str, Any]]], device: Device) -> str | None:
        """Why one of the images cannot run on the device, or None when they can (or nobody knows)."""
        architecture = image_architecture(device.architecture)
        if architecture is None:
            return None
        for image, built_for in platforms.items():
            if not built_for or any(p["os"] == "linux" and _runs(p, device.architecture) for p in built_for):
                continue
            names = ", ".join(
                sorted("/".join(filter(None, (p["os"], p["architecture"], p.get("variant")))) for p in built_for)
            )
            version = _ARM_VERSIONS.get((device.architecture or "").strip().lower())
            variant = f"/v{version}" if version else ""
            return f"The image {image} is built for {names}, but the device is linux/{architecture}{variant}."
        return None

    # --- devices ------------------------------------------------------------

    def _desired_repositories(self, device: Device, workload_key: str) -> set[str]:
        """namespace/repository of the workload's desired images that are in our registry."""
        row = self.session.scalar(
            select(DeviceSoftware).where(
                DeviceSoftware.device_id == device.id,
                DeviceSoftware.workload_key == workload_key,
                DeviceSoftware.organization_id == device.organization_id,
            )
        )
        if row is None:
            return set()
        specs: list[dict[str, Any]] = []
        if row.desired_deployment_id is not None and row.sync_status != SoftwareSyncStatus.CANCELLED.value:
            specs.append(row.desired_spec or {})
        if (
            workload_key == OS_WORKLOAD_KEY
            and row.installed_deployment_id is not None
            and row.installed_deployment_id != row.desired_deployment_id
        ):
            # Kairos keeps a rollback only after re-installing the OS that ran before
            # (docs/fleet/os-updates.md): its image stays pullable until the device
            # reports the new update installed.
            installed = self.session.get(Deployment, row.installed_deployment_id)
            if installed is not None and installed.organization_id == device.organization_id:
                specs.append(installed.spec or {})
        host = f"{self.settings.registry_public_host}/"
        found = set()
        for image, _ in (pair for spec in specs for pair in registry_images(spec)):
            repository = image.removeprefix(host).rpartition(":")[0]
            name = repository.partition("/")[0]
            namespace = self.session.get(RegistryNamespace, name)
            # Specs are written by us, but the namespace decides whose images a device can read.
            if image.startswith(host) and namespace and namespace.organization_id == device.organization_id:
                found.add(repository)
            elif image.startswith(host) and name == HUB_NAMESPACE and namespace is None:
                found.add(repository)  # MeteorHub images: every organization may pull them
        return found

    def issue_pull_token(self, *, device: Device, workload_key: str) -> AgentPullTokenResponse:
        """A short-lived password that can only pull the repositories an operator deployed to this device."""
        if self.registry is None or not self._desired_repositories(device, workload_key):
            raise NotFoundError("registry_image_not_desired", "This workload has no image in the registry.")
        password, expires_at = sign_pull_password(
            self.session, self.settings, device_id=device.id, workload_key=workload_key, ttl=PULL_PASSWORD_SECONDS
        )
        self.session.commit()
        return AgentPullTokenResponse(
            registry=self.settings.registry_public_host,
            username=PULL_USERNAME,
            password=password,
            expires_at=expires_at,
        )

    def pullable_repositories(self, password: str) -> tuple[Device, set[str]] | None:
        """The device behind a pull password and what it may pull now; None when it is not valid (any more)."""
        try:
            claims = verify_pull_password(self.session, self.settings, password)
            device = self.session.get(Device, uuid.UUID(claims["sub"]))
        except (jwt.PyJWTError, KeyError, ValueError):
            return None
        if device is None or not device.is_enabled or device.credential_hash is None:
            return None
        # Checked again: the Deploy may be replaced since the password was issued.
        repositories = self._desired_repositories(device, str(claims.get("workload_key")))
        return (device, repositories) if repositories else None
