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
import unicodedata
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.core.exceptions import ValidationAppError


class ArtifactKind(enum.StrEnum):
    # firmware, configuration and other were removed: nothing installed them.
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


class MeteorCloudBinding(BaseModel):
    """Binds a workload to an application identity (contracts/data-plane-v1.md).

    The agent mints a device-scoped data-plane token for the application, mounts it
    into the workload as a file and sets the METEORCLOUD_* environment variables.
    """

    application: str = Field(min_length=2, max_length=63, pattern=r"^[a-z][a-z0-9-]{1,62}$")
    environment: str = Field(default="production", pattern=r"^[a-z][a-z0-9-]{0,31}$")


_VOLUME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}:(/[^:\s]+)(:ro)?")
_DEVICE_RE = re.compile(r"(/dev/[A-Za-z0-9._/-]+)(:/dev/[A-Za-z0-9._/-]+)?(:[rwm]{1,3})?")
_BIND_RE = re.compile(r"(/[^:\s]*):(/[^:\s]+)(:ro|:rw)?")
_ENV_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_.-]{0,127}")


def check_named_volumes(value: list[str]) -> list[str]:
    """``name:/path`` or ``name:/path:ro`` entries, one per target; ValueError otherwise."""
    targets = set()
    for entry in value:
        match = _VOLUME_RE.fullmatch(entry)
        if match is None or any(part in ("", ".", "..") for part in match[1].rstrip("/").split("/")[1:]):
            raise ValueError(f"{entry!r} is not name:/path or name:/path:ro")
        target = match[1].rstrip("/")
        if not target or target == "/run" or target.startswith("/run/secrets"):
            raise ValueError(f"a volume cannot be mounted at {match[1]}")
        if target == "/dev" or target.startswith("/dev/"):
            # A volume there is an empty directory, not the device: host devices go in devices.
            raise ValueError(f"a volume cannot be mounted at {match[1]}; give host devices in devices")
        if target in targets:
            raise ValueError(f"two volumes are mounted at {target}")
        targets.add(target)
    return value


def check_devices(value: list[str]) -> list[str]:
    """Host devices: ``/dev/name`` or ``/dev/name:/dev/name[:rwm]``; ValueError otherwise."""
    for entry in value:
        match = _DEVICE_RE.fullmatch(entry)
        if match is None or ".." in entry.split("/"):
            raise ValueError(f"{entry!r} is not /dev/name or /dev/name:/dev/name[:rwm]")
    return value


def check_binds(value: list[str]) -> list[str]:
    """Host paths: ``/path/on/device:/path/in/container`` or with ``:ro``; ValueError otherwise.

    Never the device's whole file system, and nothing at ``/run`` or under ``/run/secrets``.
    """
    targets = set()
    for entry in value:
        if "$" in entry:
            # Compose would fill it in on the device, after the host access check.
            raise ValueError(f"{entry!r}: write the paths out; ${{...}} is not allowed in host paths")
        match = _BIND_RE.fullmatch(entry)
        # "." and ".." parts are refused: "/./" or "/a/.." would be the whole file system.
        if match is None or any({".", ".."} & set(path.split("/")) for path in (match[1], match[2])):
            raise ValueError(f"{entry!r} is not /path/on/device:/path/in/container or ...:ro")
        host, target = match[1].rstrip("/") or "/", match[2].rstrip("/")
        if host == "/":
            raise ValueError("the device's whole file system cannot be mounted")
        if not target or target == "/run" or target.startswith("/run/secrets"):
            raise ValueError(f"nothing can be mounted at {match[2]}")
        if target in targets:
            raise ValueError(f"two paths are mounted at {target}")
        targets.add(target)
    return value


def check_one_mount_per_path(volumes: list[str], binds: list[str], files: list[str] | None = None) -> None:
    """Named volumes, host paths and bundle files never share a container path; ValueError otherwise."""
    volume_targets = {entry.split(":")[1].rstrip("/") for entry in volumes}
    for entry in binds:
        target = entry.split(":")[1].rstrip("/")
        if target in volume_targets:
            raise ValueError(f"a volume and a host path are both mounted at {target}")
    taken = volume_targets | {entry.split(":")[1].rstrip("/") for entry in binds}
    for entry in files or []:
        target = entry.split(":")[1].rstrip("/")
        if target in taken:
            raise ValueError(f"a stack file and another mount are both at {target}")


# A file of a stack bundle: "nginx/nginx.conf", relative to the stack root (where compose.yaml is).
_BUNDLE_PART_RE = re.compile(r"[A-Za-z0-9_@+=,.-][A-Za-z0-9_ @+=,.~-]*")
BUNDLE_PATH_MAX = 255
# Names at the root that the bundle's own Compose file uses.
RESERVED_BUNDLE_PATHS = frozenset({"compose.yaml", "compose.yml", "docker-compose.yml", "docker-compose.yaml"})


def bundle_path_problem(path: str, reserved: frozenset[str] = RESERVED_BUNDLE_PATHS) -> str | None:
    """Why ``path`` cannot be a file of a stack (or systemd) bundle, or None.

    Paths are relative with "/" between parts: no leading "/", no "." or ".." parts, no
    backslash, no empty part and no control characters, at most 255 characters. A stack's
    root names in ``reserved`` belong to its Compose file.
    """
    if not path or len(path) > BUNDLE_PATH_MAX:
        return f"{path!r}: a file path has 1 to {BUNDLE_PATH_MAX} characters"
    if path.startswith("/") or "\\" in path or ":" in path:
        return f"{path!r}: give a path relative to the stack, with / between folders and no :"
    parts = path.split("/")
    if any(part in ("", ".", "..") for part in parts):
        return f"{path!r}: a file path has no empty, . or .. parts"
    if any(_BUNDLE_PART_RE.fullmatch(part) is None or part.endswith(" ") for part in parts):
        return f"{path!r}: use letters, digits, spaces and . _ - @ + = , ~ in file names"
    if parts[0] in reserved:
        return f"{path}: the stack's Compose file is written at {parts[0]}; give the file another name"
    return None


# "./nginx/nginx.conf:/etc/nginx/nginx.conf:ro": a file or folder of the bundle mounted into a service.
_FILE_MOUNT_RE = re.compile(r"\./([^:\s][^:]*?)/*:(/[^:\s]+)(:ro|:rw)?")


def check_file_mounts(value: list[str]) -> list[str]:
    """``./path/in/stack:/path/in/container[:ro]`` entries, one per target, always read-only; ValueError otherwise.

    The stack's files are replaced with each version, so they are mounted read-only: data a
    service writes belongs in a named volume. An entry without ``:ro`` is stored with it.
    """
    targets = set()
    out = []
    for entry in value:
        if "$" in entry:
            # Compose would fill it in on the device, after these checks.
            raise ValueError(f"{entry!r}: write the paths out; ${{...}} is not allowed in file mounts")
        match = _FILE_MOUNT_RE.fullmatch(entry)
        if match is None:
            raise ValueError(f"{entry!r} is not ./path/in/stack:/path/in/container or ...:ro")
        problem = bundle_path_problem(match[1])
        if problem:
            raise ValueError(problem)
        target = match[2].rstrip("/")
        if any(part in (".", "..") for part in target.split("/")):
            raise ValueError(f"{entry!r}: the container path has no . or .. parts")
        if not target or target == "/run" or target.startswith("/run/secrets"):
            raise ValueError(f"nothing can be mounted at {match[2]}")
        if target in targets:
            raise ValueError(f"two stack files are mounted at {target}")
        if match[3] == ":rw":
            raise ValueError(
                f"{entry!r}: stack files are mounted read-only (each version replaces them); "
                "keep data a service writes in a named volume"
            )
        targets.add(target)
        out.append(f"./{match[1]}:{match[2]}:ro")
    return out


def file_mount_source(entry: str) -> str:
    """The stack path of a file mount: "./nginx/:/etc/nginx" is "nginx"."""
    return entry.split(":", 1)[0][2:].rstrip("/")


class BundleFile(BaseModel):
    """One file of a stack bundle, as the signed spec lists it (the agent checks each one)."""

    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1, max_length=BUNDLE_PATH_MAX)
    size_bytes: int = Field(ge=0)
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")

    @field_validator("path")
    @classmethod
    def _check_path(cls, value: str) -> str:
        problem = bundle_path_problem(value)
        if problem:
            raise ValueError(problem)
        return value


class SystemdFile(BundleFile):
    """One file of a systemd bundle; ``executable`` files are unpacked with mode 0755."""

    executable: bool = False

    @field_validator("path")
    @classmethod
    def _check_path(cls, value: str) -> str:
        problem = bundle_path_problem(value, frozenset())
        if problem:
            raise ValueError(problem)
        return value


def check_bundle_file_list[F: BundleFile](value: list[F]) -> list[F]:
    """Each path once, never both a file and a folder, no two that differ only in case; sorted."""
    paths = [item.path for item in value]
    if len(set(paths)) != len(paths):
        raise ValueError("files lists each path once")
    lowered = {path.lower() for path in paths}
    prefixes = {"/".join(path.split("/")[:end]) for path in paths for end in range(1, path.count("/") + 1)}
    clash = sorted(set(paths) & prefixes)
    if clash:
        raise ValueError(f"{clash[0]} is a file and a folder")
    if len(lowered) != len(paths):
        raise ValueError("two files differ only in upper and lower case")
    return sorted(value, key=lambda item: item.path)


def missing_file_mounts(services: list[dict[str, Any]], paths: set[str]) -> list[tuple[str, str]]:
    """(service, entry) of file mounts with no bundle file at that path or under that folder."""
    folders = {"/".join(path.split("/")[:end]) for path in paths for end in range(1, path.count("/") + 1)}
    return [
        (service["name"], entry)
        for service in services
        for entry in service.get("files") or []
        if file_mount_source(entry) not in paths and file_mount_source(entry) not in folders
    ]


def unmounted_files(services: list[dict[str, Any]], paths: set[str]) -> list[str]:
    """Bundle files that no service mounts (themselves or a folder they are in)."""
    sources = {file_mount_source(entry) for service in services for entry in service.get("files") or []}
    return sorted(
        path for path in paths if not any(path == source or path.startswith(source + "/") for source in sources)
    )


# Unit names the device's helper accepts (agent-go internal/helper/systemd.go).
UNIT_NAME_RE = re.compile(r"[a-z0-9][a-z0-9._-]{0,54}\.service")
# Where a device unpacks a systemd bundle; the unit refers to its files under <dir>/<name>/current/.
SYSTEMD_APPS_DIR = "/opt/meteor/apps"


def unit_name_problem(name: str) -> str | None:
    """Why ``name`` cannot be a unit a device installs, or None."""
    if not UNIT_NAME_RE.fullmatch(name):
        return (
            f"{name!r} is not a unit name: lowercase letters, digits, '.', '_' and '-', "
            "ending in .service, at most 63 characters"
        )
    if name.startswith("meteorcli"):
        return "meteorcli units belong to the device agent"
    return None


def default_unit_name(file_name: str | None, artifact_name: str) -> str:
    """The unit name of a systemd artifact that does not give one.

    The uploaded file's name when it is a unit name (``camera.service``), else one made from the
    artifact's name (``My Camera`` → ``my-camera.service``).
    """
    base = (file_name or "").rsplit("/", 1)[-1]
    if base.endswith(".service") and not unit_name_problem(base):
        return base
    # Stripped as the artifact's name is when it is saved, so review and upload agree.
    plain = (
        unicodedata.normalize("NFKD", artifact_name.strip().rsplit("/", 1)[-1].strip())
        .encode("ascii", "ignore")
        .decode()
    )
    slug = re.sub(r"[^a-z0-9._-]+", "-", plain.lower())
    slug = re.sub(r"^[^a-z0-9]+", "", slug.removesuffix(".service"))[:54].rstrip("-._")
    if not slug or slug.startswith("meteorcli"):
        slug = f"app-{slug}".rstrip("-")[:54].rstrip("-._")
    return f"{slug}.service"


def systemd_app_dir(unit_name: str) -> str:
    """The stable directory a bundle's unit runs its files from: /opt/meteor/apps/<name>/current."""
    return f"{SYSTEMD_APPS_DIR}/{unit_name.removesuffix('.service')}/current"


class SystemdSpec(BaseModel):
    unit_name: str = Field(min_length=1, max_length=255)
    start: bool = True
    health_check: HealthCheck | None = None
    # A systemd bundle: the files the unit runs, shipped with it in the artifact's zip
    # (app/artifacts/systemd_bundles.py). Written by the control plane from the upload.
    files: list[SystemdFile] = Field(default_factory=list, max_length=2000)

    @field_validator("unit_name")
    @classmethod
    def _strip_unit_name(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("unit_name must not be blank")
        return cleaned

    @field_validator("files")
    @classmethod
    def _check_files(cls, value: list[SystemdFile]) -> list[SystemdFile]:
        return check_bundle_file_list(value)

    @model_validator(mode="after")
    def _bundle_unit_name(self) -> SystemdSpec:
        if self.files:
            # The bundle's directory is named after the unit, and the device checks the name.
            problem = unit_name_problem(self.unit_name)
            if problem:
                raise ValueError(problem)
            if any("/" not in item.path and item.path.endswith(".service") for item in self.files):
                raise ValueError("a bundle has one unit; other .service files go in a folder")
        return self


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
    # Host access, as a stack service has it: only on device types that allow it (StackHostAccess).
    # "/dev/video0", or "/dev/ttyUSB0:/dev/ttyACM0:rw".
    devices: list[str] = Field(default_factory=list, max_length=20)
    # "/run/udev:/run/udev:ro": a path on the device mounted into the container. Not a volume.
    binds: list[str] = Field(default_factory=list, max_length=20)
    privileged: bool = False

    @field_validator("volumes")
    @classmethod
    def _check_volumes(cls, value: list[str]) -> list[str]:
        return check_named_volumes(value)

    @field_validator("devices")
    @classmethod
    def _check_devices(cls, value: list[str]) -> list[str]:
        return check_devices(value)

    @field_validator("binds")
    @classmethod
    def _check_binds(cls, value: list[str]) -> list[str]:
        return check_binds(value)

    @model_validator(mode="after")
    def _one_mount_per_path(self) -> DockerSpec:
        check_one_mount_per_path(self.volumes, self.binds)
        return self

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


_SERVICE_NAME = r"^[a-z0-9][a-z0-9_-]{0,62}$"
_EXPOSE_RE = re.compile(r"[0-9]{1,5}(-[0-9]{1,5})?(/(tcp|udp))?")
DependsOnCondition = Literal["service_started", "service_healthy", "service_completed_successfully"]


class StackHealthcheck(BaseModel):
    """A Compose ``healthcheck``: ``test`` is ``["CMD", ...]``, ``["CMD-SHELL", "..."]`` or ``["NONE"]``."""

    model_config = ConfigDict(extra="forbid")

    test: list[str] = Field(min_length=1, max_length=64)
    interval_seconds: int | None = Field(default=None, ge=1, le=3600)
    timeout_seconds: int | None = Field(default=None, ge=1, le=3600)
    retries: int | None = Field(default=None, ge=1, le=100)
    start_period_seconds: int | None = Field(default=None, ge=0, le=3600)

    @field_validator("test")
    @classmethod
    def _check_test(cls, value: list[str]) -> list[str]:
        if value[0] not in ("CMD", "CMD-SHELL", "NONE"):
            raise ValueError('healthcheck test starts with "CMD", "CMD-SHELL" or "NONE"')
        if value[0] != "NONE" and len(value) < 2:
            raise ValueError("healthcheck test needs a command after " + value[0])
        return value


class StackService(BaseModel):
    """One container of a stack, as the stack builder edits it (issue: stack builder).

    The control plane renders the Compose file from these; devices never see this model,
    only the file. Services reach each other by ``name`` on the stack's own network.
    """

    model_config = ConfigDict(extra="forbid")

    name: str = Field(pattern=_SERVICE_NAME)
    # "registry.example.com/acme/web:1.4" (this platform's registry) or any other image ("nginx:1.27").
    image: str = Field(min_length=1, max_length=512, pattern=r"^[^\s]+$")
    # sha256 manifest digest; set when the stack is saved.
    image_digest: str | None = Field(default=None, pattern=r"^sha256:[a-f0-9]{64}$")
    # Replaces the image's entrypoint ("sh" for an image whose entrypoint is its program).
    entrypoint: list[str] | None = Field(default=None, max_length=64)
    command: list[str] | None = Field(default=None, max_length=64)
    environment: dict[str, str] = Field(default_factory=dict, max_length=200)
    # Published on the device ("8080:80"). Other services in the stack need no published port.
    ports: list[str] = Field(default_factory=list, max_length=50)
    # Ports only other services of the stack use ("1883"); written as Compose "expose".
    expose: list[str] = Field(default_factory=list, max_length=50)
    volumes: list[str] = Field(default_factory=list, max_length=20)
    # Services this one starts after, and what it waits for.
    depends_on: dict[str, DependsOnCondition] = Field(default_factory=dict, max_length=50)
    restart: Literal["no", "always", "on-failure", "unless-stopped"] = "unless-stopped"
    healthcheck: StackHealthcheck | None = None
    resources: DockerResources | None = None
    # Size of /dev/shm (Docker's default is 64 MB; video apps such as Frigate need more).
    shm_size_mb: int | None = Field(default=None, ge=1, le=8192)
    # Named networks of the stack; none means the stack's default network.
    networks: list[str] = Field(default_factory=list, max_length=10)
    # Host access: only on device types that allow it (StackHostAccess).
    # "/dev/video0", or "/dev/ttyUSB0:/dev/ttyACM0:rw" (device path in the container, permissions).
    devices: list[str] = Field(default_factory=list, max_length=20)
    # "/opt/models:/models:ro": a path on the device mounted into the container.
    binds: list[str] = Field(default_factory=list, max_length=20)
    # "./nginx/nginx.conf:/etc/nginx/nginx.conf:ro": a file or folder of the stack bundle (spec files).
    files: list[str] = Field(default_factory=list, max_length=50)
    # "host": share the device's network (other services cannot reach it by name).
    network_mode: Literal["host"] | None = None
    privileged: bool = False

    @field_validator("devices")
    @classmethod
    def _check_devices(cls, value: list[str]) -> list[str]:
        return check_devices(value)

    @field_validator("binds")
    @classmethod
    def _check_binds(cls, value: list[str]) -> list[str]:
        return check_binds(value)

    @field_validator("files")
    @classmethod
    def _check_files(cls, value: list[str]) -> list[str]:
        return check_file_mounts(value)

    @model_validator(mode="after")
    def _one_mount_per_path(self) -> StackService:
        check_one_mount_per_path(self.volumes, self.binds, self.files)
        return self

    @model_validator(mode="after")
    def _host_network_has_no_ports(self) -> StackService:
        if self.network_mode == "host" and (self.ports or self.expose or self.networks):
            raise ValueError(
                f"{self.name} uses the device's network: its ports are the device's, so it takes no "
                "ports, expose or networks"
            )
        return self

    @field_validator("environment")
    @classmethod
    def _check_environment(cls, value: dict[str, str]) -> dict[str, str]:
        for name, text in value.items():
            if not _ENV_NAME_RE.fullmatch(name):
                raise ValueError(f"{name!r} is not an environment variable name")
            if "\x00" in text:
                raise ValueError(f"{name} contains a NUL character")
        return value

    @field_validator("ports")
    @classmethod
    def _check_ports(cls, value: list[str]) -> list[str]:
        for entry in value:
            if not _published_port_ok(entry) and not _container_port_ok(entry.strip()):
                raise ValueError(f"{entry!r} is not a port such as 8080:80 or 127.0.0.1:8080:80/udp")
        return _reject_wide_host_ranges(value)

    @field_validator("expose")
    @classmethod
    def _check_expose(cls, value: list[str]) -> list[str]:
        for entry in value:
            if not _container_port_ok(entry):
                raise ValueError(f"{entry!r} is not a container port such as 1883 or 5353/udp")
        return value

    @field_validator("volumes")
    @classmethod
    def _check_volumes(cls, value: list[str]) -> list[str]:
        return check_named_volumes(value)

    @field_validator("networks")
    @classmethod
    def _check_networks(cls, value: list[str]) -> list[str]:
        if any(re.fullmatch(_SERVICE_NAME, name) is None for name in value) or len(set(value)) != len(value):
            raise ValueError("networks lists network names (a-z, 0-9, _ and -) once each")
        return value


def _check_services(services: list[StackService]) -> list[StackService]:
    """Distinct names, ``depends_on`` naming other services without a cycle, no host port twice."""
    names = [service.name for service in services]
    duplicate = sorted({name for name in names if names.count(name) > 1})
    if duplicate:
        raise ValueError(f"two services are named {duplicate[0]}")
    graph = {service.name: set(service.depends_on) for service in services}
    for service in services:
        for other in service.depends_on:
            if other == service.name:
                raise ValueError(f"{service.name} cannot depend on itself")
            if other not in graph:
                raise ValueError(f"{service.name} depends on {other}, which is not a service of this stack")
    visiting: set[str] = set()
    done: set[str] = set()

    def visit(name: str, path: list[str]) -> None:
        if name in done:
            return
        if name in visiting:
            cycle = path[path.index(name) :] + [name]
            raise ValueError(f"services depend on each other in a cycle: {' -> '.join(cycle)}")
        visiting.add(name)
        for other in sorted(graph[name]):
            visit(other, [*path, name])
        visiting.discard(name)
        done.add(name)

    for name in names:
        visit(name, [])
    # (port, protocol) -> {address, or None for all addresses: service}. All addresses overlap
    # any one address; two distinct addresses do not. Each binding is one lookup, not a scan.
    seen: dict[tuple[int, str], dict[str | None, str]] = {}
    published = sum(_host_port_count(entry) for service in services for entry in service.ports)
    if published > _MAX_STACK_HOST_PORTS:
        raise ValueError(f"the stack publishes {published} host ports; at most {_MAX_STACK_HOST_PORTS}")
    for service in services:
        for binding in docker_host_ports({"ports": service.ports}):
            address = None if binding.host_ip in (None, "0.0.0.0", "::") else binding.host_ip
            taken = seen.setdefault((binding.port, binding.protocol), {})
            other = (
                taken.get(address) or taken.get(None) or (next(iter(taken.values()), None) if address is None else None)
            )
            if other is not None:
                raise ValueError(f"{other} and {service.name} both publish host port {binding.port}")
            taken[address] = service.name
    return services


class DockerComposeSpec(BaseModel):
    project_name: str = Field(min_length=1, max_length=255)
    env: dict[str, str] = Field(default_factory=dict)
    meteorcloud: MeteorCloudBinding | None = None
    health_check: HealthCheck | None = None
    # Images of the compose file that are in the organization's registry ("web:1.0"); stored pinned.
    registry_images: list[str] = Field(default_factory=list, max_length=20)
    # A stack made in the stack builder: the Compose file is rendered from these (app/artifacts/stacks.py).
    services: list[StackService] = Field(default_factory=list, max_length=30)
    # Secret ${VAR}s of the file: values are given with each Deploy and kept encrypted (deploy secrets).
    secret_env: list[str] = Field(default_factory=list, max_length=100)
    # A stack bundle: files shipped next to compose.yaml in the artifact's zip (app/artifacts/stack_bundles.py).
    files: list[BundleFile] = Field(default_factory=list, max_length=1000)
    # The compose file uses the device's shared local network "meteor-local" (external), which the
    # agent creates before up (deploy feature local_bus; MeteorHub apps, app/hub).
    local_bus: bool = False

    @field_validator("files")
    @classmethod
    def _check_files(cls, value: list[BundleFile]) -> list[BundleFile]:
        return check_bundle_file_list(value)

    @model_validator(mode="after")
    def _file_mounts_have_files(self) -> DockerComposeSpec:
        services = [service.model_dump() for service in self.services]
        missing = missing_file_mounts(services, {item.path for item in self.files})
        if missing:
            service, entry = missing[0]
            raise ValueError(
                f"{service}: ./{file_mount_source(entry)} is not a file or folder of the stack; add it in Files"
            )
        return self

    @field_validator("secret_env")
    @classmethod
    def _check_secret_env(cls, value: list[str]) -> list[str]:
        if any(not _ENV_NAME_RE.fullmatch(name) for name in value) or len(set(value)) != len(value):
            raise ValueError("secret_env lists environment variable names once each")
        return sorted(value)

    @model_validator(mode="after")
    def _secrets_are_not_env(self) -> DockerComposeSpec:
        both = sorted(set(self.secret_env) & set(self.env))
        if both:
            raise ValueError(f"{', '.join(both)} is in env and in secret_env")
        return self

    @field_validator("project_name")
    @classmethod
    def _strip_project_name(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("project_name must not be blank")
        return cleaned

    @field_validator("services")
    @classmethod
    def _check_services(cls, value: list[StackService]) -> list[StackService]:
        return _check_services(value)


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
    for optional in (
        "volumes",
        "resources",
        "secret_env",
        "registry_images",
        "services",
        "devices",
        "binds",
        "files",
        "compatible_device_types",
    ):
        if not validated.get(optional):
            validated.pop(optional, None)
    if validated.get("local_bus") is False:
        validated.pop("local_bus", None)
    if validated.get("privileged") is False:
        validated.pop("privileged")
    if "services" in validated:
        validated["services"] = [_compact(service) for service in validated["services"]]
    for item in validated.get("files") or []:
        # Only a systemd bundle's files have it; stored when set, so other specs keep their shape.
        if item.get("executable") is False:
            del item["executable"]
    nullable = ("registry", "image", "min_agent_version") if model is OsUpdateSpec else ("registry",)
    for name in nullable:
        if validated.get(name) is None:
            validated.pop(name, None)
    if "image_digest" in validated and validated["image_digest"] is None:
        validated.pop("image_digest")
    return validated


def _compact(value: dict[str, Any]) -> dict[str, Any]:
    """A stack service without unset or empty fields, so stored specs stay small and stable."""
    out: dict[str, Any] = {}
    for key, item in value.items():
        if isinstance(item, dict):
            item = _compact(item) if key != "environment" and key != "depends_on" else item
        # command: [] and entrypoint: [] are kept: they turn the image's default off.
        if item is None or item is False or (item == [] and key not in ("command", "entrypoint")) or item == {}:
            continue
        out[key] = item
    return out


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
        elif len(parts) > 3:
            # Compose also takes an IPv6 address without brackets: "::1:6000:6000".
            host_ip, parts = ":".join(parts[:-2]), parts[-2:]
    if len(parts) != 2 or not parts[0]:
        return None
    return host_ip, parts[0], protocol


_PORTS_RE = re.compile(r"[0-9]{1,5}(-[0-9]{1,5})?")
# Host ports one stack may publish in all (ranges counted port by port), so checking costs little.
_MAX_STACK_HOST_PORTS = 10_000


def _host_port_count(raw: str) -> int:
    """How many host ports an entry publishes; 0 for a container-only port."""
    entry = _split_port_entry(raw)
    if entry is None:
        return 0
    start, _, end = entry[1].partition("-")
    try:
        return max(1, int(end) - int(start) + 1) if end else 1
    except ValueError:
        return 0


def _ports_ok(text: str) -> bool:
    """A port (1-65535) or an ascending range of them ("8000-8010")."""
    if not _PORTS_RE.fullmatch(text):
        return False
    start, _, end = text.partition("-")
    return 1 <= int(start) <= int(end or start) <= 65535


def _container_port_ok(text: str) -> bool:
    """A container port or range, with an optional protocol ("1883", "5353/udp")."""
    return bool(_EXPOSE_RE.fullmatch(text)) and _ports_ok(text.partition("/")[0])


def _published_port_ok(raw: str) -> bool:
    """A whole ``[ip:]host:container[/protocol]`` entry: both sides ports or ranges ("8080:80")."""
    entry = _split_port_entry(raw)
    if entry is None or entry[2] not in ("tcp", "udp"):
        return False
    container = str(raw).strip().partition("/")[0].rsplit(":", 1)[1]
    return _ports_ok(entry[1]) and _ports_ok(container)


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


class StackHostAccess(BaseModel):
    """What stacks may use of a device, set on its device type (``capabilities.stack``).

    Nothing is allowed by default. ``devices`` entries are exact paths or end with ``*``
    (``/dev/ttyUSB*``); ``host_paths`` are directories whose contents may be mounted.
    """

    model_config = ConfigDict(extra="forbid")

    devices: list[str] = Field(default_factory=list, max_length=50)
    host_paths: list[str] = Field(default_factory=list, max_length=50)
    host_network: bool = False
    privileged: bool = False

    @field_validator("devices")
    @classmethod
    def _check_devices(cls, value: list[str]) -> list[str]:
        for entry in value:
            if not re.fullmatch(r"/dev/[A-Za-z0-9._/-]*\*?", entry) or ".." in entry.split("/"):
                raise ValueError(f"{entry!r} is not a device path such as /dev/video0 or /dev/ttyUSB*")
        return sorted(set(value))

    @field_validator("host_paths")
    @classmethod
    def _check_host_paths(cls, value: list[str]) -> list[str]:
        cleaned = []
        for entry in value:
            path = entry.rstrip("/")
            if not path.startswith("/") or ".." in path.split("/") or re.search(r"[:\s]", path):
                raise ValueError(f"{entry!r} is not an absolute directory such as /opt/models")
            cleaned.append(path)
        return sorted(set(cleaned))


def stack_host_access(capabilities: dict[str, Any] | None) -> StackHostAccess:
    """A device type's stack host access; nothing allowed when unset or not valid."""
    try:
        return StackHostAccess.model_validate((capabilities or {}).get("stack") or {})
    except Exception:
        return StackHostAccess()


def stack_host_needs(spec: dict[str, Any] | None) -> list[tuple[str, str]]:
    """What a stack uses of the device: ``(kind, value)`` with kind device, host_path, host_network or privileged."""
    needs: list[tuple[str, str]] = []
    for service in (spec or {}).get("services") or []:
        needs.extend(("device", entry.split(":", 1)[0]) for entry in service.get("devices") or [])
        needs.extend(("host_path", entry.split(":", 1)[0].rstrip("/")) for entry in service.get("binds") or [])
        if service.get("network_mode") == "host":
            needs.append(("host_network", service["name"]))
        if service.get("privileged"):
            needs.append(("privileged", service["name"]))
    return list(dict.fromkeys(needs))


def docker_host_needs(spec: dict[str, Any] | None) -> list[tuple[str, str]]:
    """What a single container uses of the device, as :func:`stack_host_needs` says it for a stack."""
    spec = spec or {}
    name = str(spec.get("container_name") or "the container")
    needs: list[tuple[str, str]] = []
    needs.extend(("device", entry.split(":", 1)[0]) for entry in spec.get("devices") or [])
    needs.extend(("host_path", entry.split(":", 1)[0].rstrip("/")) for entry in spec.get("binds") or [])
    if spec.get("privileged"):
        needs.append(("privileged", name))
    return list(dict.fromkeys(needs))


def host_needs(kind: str, spec: dict[str, Any] | None) -> list[tuple[str, str]]:
    """What a workload of ``kind`` uses of the device (nothing for systemd)."""
    if kind == ArtifactKind.DOCKER_COMPOSE.value:
        return stack_host_needs(spec)
    if kind == ArtifactKind.DOCKER.value:
        return docker_host_needs(spec)
    return []


def _under(path: str, directory: str) -> bool:
    return directory == "/" or path == directory or path.startswith(directory + "/")


def host_access_problem(needs: list[tuple[str, str]], access: StackHostAccess, type_name: str) -> str | None:
    """Why a device type does not allow what a stack needs, or None when it does."""
    for kind, value in needs:
        if kind == "device" and not any(
            value == allowed or (allowed.endswith("*") and value.startswith(allowed[:-1])) for allowed in access.devices
        ):
            return f"Device type {type_name} does not allow {value}."
        if kind == "host_path" and not any(_under(value, allowed) for allowed in access.host_paths):
            return f"Device type {type_name} does not allow mounting {value}."
        if kind == "host_network" and not access.host_network:
            return f"Device type {type_name} does not allow the device's network ({value})."
        if kind == "privileged" and not access.privileged:
            return f"Device type {type_name} does not allow privileged containers ({value})."
    return None
