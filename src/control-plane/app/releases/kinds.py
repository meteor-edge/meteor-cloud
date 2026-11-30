"""Release kind registry: which artifact types and specs each kind accepts."""

from __future__ import annotations

import enum
import re
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.artifacts.models import ArtifactType
from app.core.exceptions import ValidationAppError


class ReleaseKind(enum.StrEnum):
    SYSTEMD = "systemd"
    DOCKER = "docker"
    DOCKER_COMPOSE = "docker_compose"
    # The whole root filesystem, A/B (docs/fleet/os-updates.md). One per device: workload "os".
    OS_IMAGE = "os_image"


# The workload key of OS releases; no app workload may use it.
OS_WORKLOAD_KEY = "os"

# Artifact type required for each kind. docker may omit an artifact when pulling by image.
REQUIRED_ARTIFACT_TYPE: dict[ReleaseKind, ArtifactType | None] = {
    ReleaseKind.SYSTEMD: ArtifactType.SYSTEMD,
    ReleaseKind.DOCKER: ArtifactType.DOCKER,
    ReleaseKind.DOCKER_COMPOSE: ArtifactType.DOCKER_COMPOSE,
    # Mender: a .mender file. Kairos: none (an OCI image in the registry).
    ReleaseKind.OS_IMAGE: None,
}


class HealthCheck(BaseModel):
    """Wait for the workload after an update; roll back to the previous release if it fails.

    The agent counts the workload as healthy when the runtime says so (unit active,
    container running and its HEALTHCHECK passing) and ``http_url``, if set, answers
    2xx or 3xx from the device, for ``stable_seconds`` in a row. See docs/fleet/rollback.md.
    """

    timeout_seconds: int = Field(default=60, ge=5, le=1800)
    stable_seconds: int = Field(default=10, ge=0, le=600)
    http_url: str | None = Field(default=None, max_length=512, pattern=r"^https?://[^\s]+$")
    rollback: bool = True


class SystemdSpec(BaseModel):
    unit_name: str = Field(min_length=1, max_length=255)
    start: bool = True
    health_check: HealthCheck | None = None

    @field_validator("unit_name")
    @classmethod
    def _strip_unit_name(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("unit_name must not be blank")
        return cleaned


class MeteorCloudBinding(BaseModel):
    """Binds a workload to an application identity (contracts/data-plane-v1.md).

    The agent mints a device-scoped data-plane token for the application, mounts it
    into the workload as a file and sets the METEORCLOUD_* environment variables.
    """

    application: str = Field(min_length=2, max_length=63, pattern=r"^[a-z][a-z0-9-]{1,62}$")
    environment: str = Field(default="production", pattern=r"^[a-z][a-z0-9-]{0,31}$")


_VOLUME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}:(/[^:\s]+)(:ro)?")
_ENV_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_.-]{0,127}")


class DockerResources(BaseModel):
    # A misspelled limit must not be dropped silently.
    model_config = ConfigDict(extra="forbid")

    # Whole numbers: the spec is signed, and floats are not written the same everywhere.
    memory_mb: int | None = Field(default=None, ge=16, le=4_194_304)
    # 1000 = one CPU.
    cpu_millis: int | None = Field(default=None, ge=50, le=256_000)


class DockerSpec(BaseModel):
    container_name: str = Field(min_length=1, max_length=255)
    image: str | None = Field(default=None, max_length=512)
    # "meteorcloud": image is in the organization's own registry (docs/registry.md).
    registry: Literal["meteorcloud"] | None = None
    # sha256 manifest digest the device pulls instead of the tag; set when the release is saved.
    image_digest: str | None = Field(default=None, pattern=r"^sha256:[a-f0-9]{64}$")
    ports: list[str] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict)
    restart: str | None = Field(default="unless-stopped", max_length=64)
    command: str | None = Field(default=None, max_length=1024)
    meteorcloud: MeteorCloudBinding | None = None
    health_check: HealthCheck | None = None
    # "data:/var/lib/app" or "data:/etc/app:ro": named volumes of this app. Never a path on the device.
    volumes: list[str] = Field(default_factory=list, max_length=20)
    resources: DockerResources | None = None
    # Names of environment variables whose values are stored encrypted (ReleaseSecret).
    secret_env: list[str] = Field(default_factory=list, max_length=100)

    @field_validator("volumes")
    @classmethod
    def _check_volumes(cls, value: list[str]) -> list[str]:
        targets = set()
        for entry in value:
            match = _VOLUME_RE.fullmatch(entry)
            if match is None or any(part in ("", ".", "..") for part in match[1].rstrip("/").split("/")[1:]):
                raise ValueError(f"{entry!r} is not name:/path or name:/path:ro")
            target = match[1].rstrip("/")
            if not target or target == "/run" or target.startswith("/run/secrets"):
                raise ValueError(f"a volume cannot be mounted at {match[1]}")
            if target in targets:
                raise ValueError(f"two volumes are mounted at {target}")
            targets.add(target)
        return value

    @field_validator("secret_env")
    @classmethod
    def _check_secret_env(cls, value: list[str]) -> list[str]:
        if any(not _ENV_NAME_RE.fullmatch(name) for name in value) or len(set(value)) != len(value):
            raise ValueError("secret_env lists environment variable names once each")
        return sorted(value)

    @field_validator("container_name")
    @classmethod
    def _strip_container_name(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("container_name must not be blank")
        return cleaned

    @field_validator("ports")
    @classmethod
    def _check_ports(cls, value: list[str]) -> list[str]:
        return _reject_wide_host_ranges(value)

    @field_validator("image")
    @classmethod
    def _strip_image(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return value.strip() or None


class DockerComposeSpec(BaseModel):
    project_name: str = Field(min_length=1, max_length=255)
    env: dict[str, str] = Field(default_factory=dict)
    meteorcloud: MeteorCloudBinding | None = None
    health_check: HealthCheck | None = None
    # Images of the compose file that are in the organization's registry ("web:1.0"); stored pinned.
    registry_images: list[str] = Field(default_factory=list, max_length=20)

    @field_validator("project_name")
    @classmethod
    def _strip_project_name(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("project_name must not be blank")
        return cleaned


_ARTIFACT_NAME_RE = r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,127}$"
_SEMVER_RE = re.compile(r"(\d+)\.(\d+)\.(\d+)")


class OsImageSpec(BaseModel):
    """An A/B OS release (docs/fleet/os-updates.md).

    ``engine`` must be the one in the device's image (``capabilities.os.engine``).
    ``artifact_name`` is what the device reports as booted once the update runs: the
    agent compares it to decide that the new OS came up. Mender releases carry a
    ``.mender`` artifact (type ``os_update``); Kairos releases name an OCI image in the
    organization's registry (``registry: meteorcloud``), pinned to its digest on save.
    """

    model_config = ConfigDict(extra="forbid")

    engine: Literal["mender", "kairos"] = "mender"
    artifact_name: str = Field(min_length=1, max_length=128, pattern=_ARTIFACT_NAME_RE)
    # Board names (capabilities.os.device_type) the image is built for; empty: any.
    compatible_device_types: list[str] = Field(default_factory=list, max_length=32)
    # The agent must be at least this version (x.y.z) to run the update.
    min_agent_version: str | None = Field(default=None, pattern=r"^\d+\.\d+\.\d+$")
    # How long the new OS has, after it booted, to pass its checks before it is rolled back.
    commit_timeout_seconds: int = Field(default=600, ge=60, le=3600)
    registry: Literal["meteorcloud"] | None = None
    image: str | None = Field(default=None, max_length=512)
    image_digest: str | None = Field(default=None, pattern=r"^sha256:[a-f0-9]{64}$")

    @field_validator("compatible_device_types")
    @classmethod
    def _check_types(cls, value: list[str]) -> list[str]:
        if any(not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", name) for name in value):
            raise ValueError("compatible_device_types lists board names such as raspberrypi4_64")
        return sorted(set(value))

    @field_validator("image")
    @classmethod
    def _strip_image(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return value.strip() or None


def version_tuple(version: str | None) -> tuple[int, int, int] | None:
    """(major, minor, patch) of an x.y.z version (a ``-dev``-style suffix is ignored), or None."""
    match = _SEMVER_RE.match(str(version or "").lstrip("v"))
    return (int(match[1]), int(match[2]), int(match[3])) if match else None


_SPEC_MODELS: dict[ReleaseKind, type[BaseModel]] = {
    ReleaseKind.SYSTEMD: SystemdSpec,
    ReleaseKind.DOCKER: DockerSpec,
    ReleaseKind.DOCKER_COMPOSE: DockerComposeSpec,
    ReleaseKind.OS_IMAGE: OsImageSpec,
}


def validate_release_spec(kind: ReleaseKind, spec: dict[str, Any]) -> dict[str, Any]:
    """Validate and normalize kind-specific install config.

    Raise ValidationAppError when the spec does not match the kind.
    """
    model = _SPEC_MODELS[kind]
    try:
        validated = model.model_validate(spec).model_dump()
    except Exception as exc:
        raise ValidationAppError(
            "invalid_release_spec",
            f"Invalid {kind.value} release spec: {exc}",
        ) from exc
    if validated.get("health_check") is None:
        validated.pop("health_check", None)
    # Unbound workloads keep the spec shape they had before application bindings existed.
    if validated.get("meteorcloud") is None:
        validated.pop("meteorcloud", None)
    for optional in ("volumes", "resources", "secret_env", "registry_images", "compatible_device_types"):
        if not validated.get(optional):
            validated.pop(optional, None)
    for nullable in ("registry", "image", "min_agent_version") if kind == ReleaseKind.OS_IMAGE else ("registry",):
        if validated.get(nullable) is None:
            validated.pop(nullable, None)
    if "image_digest" in validated and validated["image_digest"] is None:
        validated.pop("image_digest")
    if kind != ReleaseKind.OS_IMAGE and workload_key_from_spec(kind, validated) == OS_WORKLOAD_KEY:
        raise ValidationAppError(
            "invalid_release_spec", f"{OS_WORKLOAD_KEY!r} is reserved for OS releases; choose another name."
        )
    return validated


def validate_artifact_for_kind(
    *,
    kind: ReleaseKind,
    artifact_type: ArtifactType | None,
    artifact_id: Any,
    spec: dict[str, Any],
) -> None:
    """Enforce artifact presence and type rules for a release kind.

    Raise ValidationAppError when the combination is invalid.
    """
    required = REQUIRED_ARTIFACT_TYPE[kind]
    if kind == ReleaseKind.OS_IMAGE:
        _validate_os_artifact(artifact_type=artifact_type, artifact_id=artifact_id, spec=spec)
        return
    if kind == ReleaseKind.DOCKER:
        has_image = bool(spec.get("image"))
        has_artifact = artifact_id is not None
        if spec.get("registry") and (has_artifact or not has_image):
            raise ValidationAppError(
                "invalid_release_spec",
                "A release from the container registry needs an image name and no artifact.",
            )
        if not has_image and not has_artifact:
            raise ValidationAppError(
                "invalid_release_spec",
                "A docker release needs either an image name or a docker artifact tarball.",
            )
        if has_artifact and artifact_type is not None and artifact_type != ArtifactType.DOCKER:
            raise ValidationAppError(
                "artifact_type_mismatch",
                f"A docker release requires a docker artifact, not {artifact_type.value}.",
            )
        return

    if artifact_id is None or artifact_type is None:
        raise ValidationAppError(
            "artifact_required",
            f"A {kind.value} release requires an artifact.",
        )
    if required is not None and artifact_type != required:
        raise ValidationAppError(
            "artifact_type_mismatch",
            f"A {kind.value} release requires a {required.value} artifact, not {artifact_type.value}.",
        )


def _validate_os_artifact(*, artifact_type: ArtifactType | None, artifact_id: Any, spec: dict[str, Any]) -> None:
    if spec.get("engine", "mender") == "kairos":
        if artifact_id is not None or spec.get("registry") != "meteorcloud" or not spec.get("image"):
            raise ValidationAppError(
                "invalid_release_spec",
                "A Kairos OS release names an image in the container registry (registry: meteorcloud) "
                "and has no artifact.",
            )
        return
    if spec.get("registry") or spec.get("image") or spec.get("image_digest"):
        raise ValidationAppError("invalid_release_spec", "A Mender OS release has no container image.")
    if artifact_id is None or artifact_type is None:
        raise ValidationAppError("artifact_required", "A Mender OS release requires a .mender artifact (os_update).")
    if artifact_type != ArtifactType.OS_UPDATE:
        raise ValidationAppError(
            "artifact_type_mismatch",
            f"A Mender OS release requires an os_update artifact (.mender), not {artifact_type.value}.",
        )


def workload_key_from_spec(kind: ReleaseKind, spec: dict[str, Any]) -> str:
    """Stable per-device workload key derived from the install spec."""
    if kind == ReleaseKind.OS_IMAGE:
        return OS_WORKLOAD_KEY
    if kind == ReleaseKind.SYSTEMD:
        return str(spec["unit_name"])
    if kind == ReleaseKind.DOCKER:
        return str(spec["container_name"])
    return str(spec["project_name"])


@dataclass(frozen=True)
class HostPortBinding:
    """A port a docker release binds on the device itself (the left side of ``host:container``)."""

    port: int
    host_ip: str | None
    protocol: str

    @property
    def loopback_only(self) -> bool:
        """Bound to localhost: other workloads are unaffected, but WireGuard cannot reach it."""
        return self.host_ip in {"127.0.0.1", "::1", "localhost"}


_MAX_RANGE = 1024


def _port_range(text: str) -> list[int]:
    start, _, end = text.partition("-")
    first = int(start)
    last = int(end) if end else first
    if not (1 <= first <= last <= 65535) or last - first >= _MAX_RANGE:
        return []
    return list(range(first, last + 1))


def _split_port_entry(raw: Any) -> tuple[str | None, str, str] | None:
    """``(host_ip, host_ports_text, protocol)`` for a ``host:container`` entry, else None."""
    text = str(raw).strip()
    mapping, _, protocol = text.partition("/")
    protocol = (protocol or "tcp").lower()
    host_ip: str | None = None
    if mapping.startswith("["):
        closing = mapping.find("]")
        if closing == -1:
            return None
        host_ip = mapping[1:closing]
        mapping = mapping[closing + 1 :].lstrip(":")
        parts = mapping.split(":")
    else:
        parts = mapping.split(":")
        if len(parts) == 3:
            host_ip = parts.pop(0) or None
    if len(parts) != 2 or not parts[0]:
        return None
    return host_ip, parts[0], protocol


def docker_host_ports(spec: dict[str, Any]) -> list[HostPortBinding]:
    """Host ports a docker release spec publishes, from Docker's ``ports`` short syntax.

    ``"8080:80"``, ``"127.0.0.1:8080:80"``, ``"[::1]:8080:80"``, ``"8000-8001:8000-8001"`` and
    ``"8080:80/udp"`` bind host ports; ``"80"`` (container only) gets a random host port and
    cannot conflict, so it is left out. Unparseable entries are skipped. New releases cannot
    declare a host range of ``_MAX_RANGE`` ports or more (see ``DockerSpec``).
    """
    bindings: list[HostPortBinding] = []
    for raw in spec.get("ports") or []:
        entry = _split_port_entry(raw)
        if entry is None:
            continue
        host_ip, host_ports, protocol = entry
        try:
            ports = _port_range(host_ports)
        except ValueError:
            continue
        if host_ip in {"0.0.0.0", "::"}:
            host_ip = None
        bindings.extend(HostPortBinding(port=port, host_ip=host_ip, protocol=protocol) for port in ports)
    return bindings


def _reject_wide_host_ranges(ports: list[str]) -> list[str]:
    """Port conflict checks expand host ranges, so a range that would be dropped is refused."""
    for raw in ports:
        entry = _split_port_entry(raw)
        if entry is None:
            continue
        start, _, end = entry[1].partition("-")
        try:
            first, last = int(start), int(end) if end else int(start)
        except ValueError:
            continue
        if last - first >= _MAX_RANGE:
            raise ValueError(
                f"port range {entry[1]} spans {last - first + 1} host ports; "
                f"publish fewer than {_MAX_RANGE} ports per entry"
            )
    return ports
