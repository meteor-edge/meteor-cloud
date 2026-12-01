"""Artifact kinds and their install specs.

The kind says how a device applies an artifact (``docker``, ``systemd``, …). Kinds a
device installs as a workload carry an install ``spec``, validated by the kind's model
here: unit name, container name, ports, compose project, health check. The ``docker``,
``docker_compose`` and ``systemd`` values are the same strings the device agent and the
signed desired software use for workload kinds, so they must not be renamed.
"""

from __future__ import annotations

import enum
import re
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core.exceptions import ValidationAppError


class ArtifactKind(enum.StrEnum):
    # firmware, configuration and other were removed (migration 0014): nothing installed them.
    # A flashable disk image (.img/.img.xz) for the public OS image API and the imager.
    OS_IMAGE = "os_image"
    # An A/B update of the whole root filesystem for devices already running an A/B image
    # (docs/fleet/os-updates.md): a Mender .mender file, or a Kairos image in the registry.
    OS_UPDATE = "os_update"
    DOCKER = "docker"
    DOCKER_COMPOSE = "docker_compose"
    SYSTEMD = "systemd"


class ArtifactSource(enum.StrEnum):
    """Where an artifact's content is: exactly one of these."""

    # Bytes in object storage, with a SHA-256.
    FILE = "file"
    # An image in the organization's own registry, pinned by manifest digest.
    REGISTRY_IMAGE = "registry_image"
    # An image in another registry, pinned by digest when it can be resolved.
    EXTERNAL_IMAGE = "external_image"


class HealthCheck(BaseModel):
    """Wait for the workload after an update; roll back to the previous version if it fails.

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
    # sha256 manifest digest the device pulls instead of the tag; set when it is saved.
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
    # Names of environment variables whose values are stored encrypted (release secrets for now).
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


# The workload key of OS updates; no app workload may use it.
OS_WORKLOAD_KEY = "os"

_ARTIFACT_NAME_RE = r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,127}$"
_SEMVER_RE = re.compile(r"(\d+)\.(\d+)\.(\d+)")


class OsUpdateSpec(BaseModel):
    """An A/B OS update (docs/fleet/os-updates.md).

    ``engine`` must be the one in the device's image (``capabilities.os.engine``).
    ``artifact_name`` is what the device reports as booted once the update runs: the
    agent compares it to decide that the new OS came up. A Mender update is an uploaded
    ``.mender`` file; a Kairos update is an image in the organization's registry, whose
    reference and digest come from the artifact (``image``, ``image_digest``, ``registry``).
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
    # Kairos only, set from the artifact at deploy time.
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


# Kinds a device installs as a workload, and the model of their install spec.
SPEC_MODELS: dict[ArtifactKind, type[BaseModel]] = {
    ArtifactKind.SYSTEMD: SystemdSpec,
    ArtifactKind.DOCKER: DockerSpec,
    ArtifactKind.DOCKER_COMPOSE: DockerComposeSpec,
    ArtifactKind.OS_UPDATE: OsUpdateSpec,
}

# Describe where an image is; on an artifact that is its source (image_ref, image_digest), not the spec.
_IMAGE_SOURCE_FIELDS = ("registry", "image_digest")
# An OS update's image is its source too.
_OS_SOURCE_FIELDS = ("registry", "image", "image_digest")


def normalize_spec(model: type[BaseModel], spec: dict[str, Any]) -> dict[str, Any]:
    """Validate ``spec`` with ``model`` and drop empty optional fields.

    Specs are signed and compared, so a field that is not set is left out rather than
    stored as null or empty: specs saved before a field existed keep the same shape.
    Pydantic's ValidationError propagates.
    """
    validated = model.model_validate(spec).model_dump()
    if validated.get("health_check") is None:
        validated.pop("health_check", None)
    if validated.get("meteorcloud") is None:
        validated.pop("meteorcloud", None)
    for optional in ("volumes", "resources", "secret_env", "registry_images", "compatible_device_types"):
        if not validated.get(optional):
            validated.pop(optional, None)
    nullable = ("registry", "image", "min_agent_version") if model is OsUpdateSpec else ("registry",)
    for name in nullable:
        if validated.get(name) is None:
            validated.pop(name, None)
    if "image_digest" in validated and validated["image_digest"] is None:
        validated.pop("image_digest")
    return validated


def validate_artifact_spec(kind: ArtifactKind, spec: dict[str, Any] | None) -> dict[str, Any] | None:
    """The normalized install spec of an artifact of this kind, or None without one.

    Only kinds in ``SPEC_MODELS`` take a spec; a spec is optional when the artifact is
    created (deploys will require it). Raise ValidationAppError (``invalid_artifact_spec``)
    for a spec that does not match the kind, a spec on a kind without one, or image source
    fields in the spec.
    """
    if spec is None:
        return None
    model = SPEC_MODELS.get(kind)
    if model is None:
        if spec:
            raise ValidationAppError(
                "invalid_artifact_spec",
                f"A {kind.value} artifact has no install spec.",
            )
        return None
    source_fields = _OS_SOURCE_FIELDS if kind == ArtifactKind.OS_UPDATE else _IMAGE_SOURCE_FIELDS
    present = [name for name in source_fields if spec.get(name) is not None]
    if present:
        raise ValidationAppError(
            "invalid_artifact_spec",
            f"{', '.join(present)} describe where an image is and are not part of an artifact spec.",
        )
    try:
        return normalize_spec(model, spec)
    except Exception as exc:
        raise ValidationAppError(
            "invalid_artifact_spec",
            f"Invalid {kind.value} artifact spec: {exc}",
        ) from exc


@dataclass(frozen=True)
class HostPortBinding:
    """A port a docker workload binds on the device itself (the left side of ``host:container``)."""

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
    """Host ports a docker spec publishes, from Docker's ``ports`` short syntax.

    ``"8080:80"``, ``"127.0.0.1:8080:80"``, ``"[::1]:8080:80"``, ``"8000-8001:8000-8001"`` and
    ``"8080:80/udp"`` bind host ports; ``"80"`` (container only) gets a random host port and
    cannot conflict, so it is left out. Unparseable entries are skipped. New specs cannot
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
