"""Artifact request and response schemas."""

from __future__ import annotations

import re
import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.artifacts.app_page import AppPage
from app.artifacts.kinds import ArtifactKind, ArtifactSource, validate_artifact_spec

# Versions are free-form (semver, dates, build ids) but must be URL/file safe.
_MAX_DEVICE_TYPES = 50
_VERSION_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]*$")


def _clean_version(value: str) -> str:
    """Trim a free-form version and reject unsafe or empty values with ValueError.

    The first character must be an ASCII letter or digit; later characters
    may also be periods, underscores, plus signs, or hyphens.
    """
    cleaned = value.strip()
    if not _VERSION_PATTERN.fullmatch(cleaned):
        raise ValueError("Version may only contain letters, numbers, '.', '_', '+', and '-'")
    return cleaned


def valid_version(value: str) -> bool:
    """Whether a value (such as an image tag) can be an artifact version as it is."""
    return len(value) <= 64 and _VERSION_PATTERN.fullmatch(value) is not None


def _clean_description(value: str | None) -> str | None:
    """Trim the description, returning None for missing or blank text."""
    if value is None:
        return None
    return value.strip() or None


class ArtifactCreate(BaseModel):
    """Metadata submitted alongside an uploaded artifact file."""

    name: str = Field(min_length=1, max_length=120)
    version: str = Field(min_length=1, max_length=64)
    kind: ArtifactKind = ArtifactKind.OS_IMAGE
    # Install defaults, checked against the kind (docker, docker_compose and systemd only).
    spec: dict[str, Any] | None = None
    # Device types the artifact is for; none means not hardware-specific.
    device_type_ids: list[uuid.UUID] = Field(default_factory=list, max_length=_MAX_DEVICE_TYPES)
    description: str | None = Field(default=None, max_length=2000)
    metadata: dict[str, Any] = Field(default_factory=dict)
    published: bool = False

    @model_validator(mode="after")
    def _only_os_images_are_published(self) -> ArtifactCreate:
        if self.published and self.kind != ArtifactKind.OS_IMAGE:
            raise ValueError("Only OS images can be shown in Meteor Imager")
        return self

    def validated_spec(self) -> dict[str, Any] | None:
        """The normalized spec; raise ValidationAppError (invalid_artifact_spec) when it does not fit the kind."""
        return validate_artifact_spec(self.kind, self.spec)

    @field_validator("device_type_ids")
    @classmethod
    def _distinct_device_types(cls, value: list[uuid.UUID]) -> list[uuid.UUID]:
        return list(dict.fromkeys(value))

    @field_validator("name")
    @classmethod
    def _strip_name(cls, value: str) -> str:
        """Trim the name and raise ValueError if it is blank."""
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Name must not be blank")
        return cleaned

    @field_validator("version")
    @classmethod
    def _validate_version(cls, value: str) -> str:
        return _clean_version(value)

    @field_validator("description")
    @classmethod
    def _strip_description(cls, value: str | None) -> str | None:
        return _clean_description(value)


class ExternalImageCreate(BaseModel):
    """An artifact for an image in another registry (Docker Hub, GHCR, ...), pulled by devices.

    Name and version default to the image's repository and tag. The digest pins it: taken from
    ``image@sha256:…``, given, or looked up in the registry when it allows anonymous pulls.
    """

    image: str = Field(min_length=1, max_length=512)
    name: str | None = Field(default=None, max_length=120)
    version: str | None = Field(default=None, max_length=64)
    image_digest: str | None = Field(default=None, pattern=r"^sha256:[a-f0-9]{64}$")
    spec: dict[str, Any] | None = None
    device_type_ids: list[uuid.UUID] = Field(default_factory=list, max_length=_MAX_DEVICE_TYPES)
    description: str | None = Field(default=None, max_length=2000)
    # README, icon, labelled settings; fields left out come from the newest version of this name.
    page: AppPage | None = None

    @field_validator("image")
    @classmethod
    def _strip_image(cls, value: str) -> str:
        return value.strip()

    @field_validator("name")
    @classmethod
    def _strip_name(cls, value: str | None) -> str | None:
        return (value or "").strip() or None

    @field_validator("version")
    @classmethod
    def _validate_version(cls, value: str | None) -> str | None:
        return None if value is None or not value.strip() else _clean_version(value)

    @field_validator("description")
    @classmethod
    def _strip_description(cls, value: str | None) -> str | None:
        return _clean_description(value)

    @field_validator("device_type_ids")
    @classmethod
    def _distinct_device_types(cls, value: list[uuid.UUID]) -> list[uuid.UUID]:
        return list(dict.fromkeys(value))


class ImageCheckRequest(BaseModel):
    """Images of an app being made, and the device types it is for (none: any device)."""

    images: list[Annotated[str, Field(min_length=1, max_length=512)]] = Field(min_length=1, max_length=30)
    device_type_ids: list[uuid.UUID] = Field(default_factory=list, max_length=_MAX_DEVICE_TYPES)


class ImageCheck(BaseModel):
    image: str
    # missing: devices cannot pull it. unknown: the registry could not be asked (message says why).
    status: Literal["ok", "missing", "unknown"]
    message: str | None = None
    architectures: list[str] = Field(default_factory=list)
    # CPUs of the device types, or of the organization's devices, that the image has no build for.
    missing_architectures: list[str] = Field(default_factory=list)
    # What the image declares: ports it listens on ("80/tcp") and folders it keeps data in.
    ports: list[str] = Field(default_factory=list)
    volumes: list[str] = Field(default_factory=list)


class ArtifactVersionCreate(BaseModel):
    """A new version of an artifact with the same content and changed settings.

    Saves uploading a large file again just to change a port. Omitted fields are copied
    from the source version, except the description, which belongs to each version.
    A spec sent as null clears the install defaults.
    """

    version: str = Field(min_length=1, max_length=64)
    spec: dict[str, Any] | None = None
    device_type_ids: list[uuid.UUID] | None = Field(default=None, max_length=_MAX_DEVICE_TYPES)
    description: str | None = Field(default=None, max_length=2000)
    # Only between docker and os_update, for an image in the registry: a pushed Kairos OS image
    # becomes an OS update this way (docs/fleet/os-updates.md). Needs a spec for the new kind.
    kind: ArtifactKind | None = None

    @field_validator("version")
    @classmethod
    def _validate_version(cls, value: str) -> str:
        return _clean_version(value)

    @field_validator("description")
    @classmethod
    def _strip_description(cls, value: str | None) -> str | None:
        return _clean_description(value)

    @field_validator("device_type_ids")
    @classmethod
    def _distinct_device_types(cls, value: list[uuid.UUID] | None) -> list[uuid.UUID] | None:
        return None if value is None else list(dict.fromkeys(value))


class ArtifactResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    organization_id: uuid.UUID
    device_type_ids: list[uuid.UUID] = Field(default_factory=list)
    # The only device type, or null with none or several. Kept for older clients: use device_type_ids.
    device_type_id: uuid.UUID | None = None
    name: str
    version: str
    kind: ArtifactKind
    source: ArtifactSource = ArtifactSource.FILE
    # Install defaults (docker, docker_compose, systemd); null when none were given.
    spec: dict[str, Any] | None = None
    description: str | None
    # source "file" only; null for images.
    file_name: str | None
    content_type: str | None
    size_bytes: int
    checksum_sha256: str | None
    # Image sources only: "registry/repository:tag" and its sha256 manifest digest.
    image_ref: str | None = None
    image_digest: str | None = None
    # Registry images: the tag was pushed again with other content; this version stays deployable.
    tag_moved_at: datetime | None = None
    platforms: list[dict[str, Any]] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(validation_alias="metadata_")
    created_by_user_id: uuid.UUID | None
    created_at: datetime
    updated_at: datetime
    # Releases that install this artifact; it cannot be deleted while this is above zero.
    # How many Deploys installed this version; a deployed version cannot be deleted.
    deployment_count: int = 0
    # Devices that have this version installed now.
    device_count: int = 0
    published: bool = False


class ArtifactPackageResponse(BaseModel):
    """All versions of one artifact (same kind and name), summarized by the newest upload."""

    name: str
    kind: ArtifactKind
    latest: ArtifactResponse
    # Versions that match the list's filters (a device type filter counts only its versions).
    version_count: int
    # Every version, whatever the filters: what deleting the artifact removes.
    all_version_count: int = 0
    # Devices that have any version of it installed now.
    device_count: int = 0


class ArtifactUpdate(BaseModel):
    """Fields that can change after upload; omitted fields stay as they are."""

    published: bool | None = None
    device_type_ids: list[uuid.UUID] | None = Field(default=None, max_length=_MAX_DEVICE_TYPES)

    @field_validator("device_type_ids")
    @classmethod
    def _distinct_device_types(cls, value: list[uuid.UUID] | None) -> list[uuid.UUID] | None:
        return None if value is None else list(dict.fromkeys(value))


class PublicOsImageDeviceType(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    name: str
    slug: str
    manufacturer: str | None
    model: str | None
    architecture: str | None


class PublicOsImage(BaseModel):
    """An OS image anyone can list and download (Meteor Imager), without login."""

    id: uuid.UUID
    name: str
    version: str
    description: str | None
    # Names of the device types, joined with ", " (null when not hardware-specific).
    device_type: str | None
    device_types: list[PublicOsImageDeviceType] = Field(default_factory=list)
    file_name: str
    content_type: str | None
    size_bytes: int
    checksum_sha256: str
    created_at: datetime
    download_url: str


class ArtifactDownloadLinkResponse(BaseModel):
    """A short-lived ticket that downloads the artifact without a bearer header.

    Browsers redeem it by submitting a form POST to ``url`` with a ``ticket`` field,
    so the ticket never appears in a URL, browser history, or proxy request logs.
    """

    url: str
    ticket: str
    expires_at: datetime


class RunningDevice(BaseModel):
    """A device that has a version of the artifact installed, and the Deploy it came with."""

    device_id: uuid.UUID
    device_name: str
    artifact_id: uuid.UUID
    version: str
    workload_key: str
    deployment_id: uuid.UUID
    deployment_name: str | None
    # When that Deploy was created; the newest one holds the settings to keep.
    deployed_at: datetime


class ArtifactPruneRequest(BaseModel):
    """Delete old versions of an artifact, keeping the newest ``keep``."""

    keep: int = Field(ge=1, le=1000)
    # The default only lists what would be deleted.
    dry_run: bool = True
    # The ids a preview listed: a real run deletes exactly these, or nothing (409) when the
    # candidates changed since (a new upload, a Deploy, a publish).
    expected_ids: list[uuid.UUID] | None = Field(default=None, max_length=1000)


class PrunedVersion(BaseModel):
    id: uuid.UUID
    version: str
    created_at: datetime


class KeptVersion(PrunedVersion):
    # deployed: a Deploy installed it (history and rollbacks need it); published: shown in Meteor Imager.
    reason: str


class ArtifactPruneResponse(BaseModel):
    dry_run: bool
    deleted: list[PrunedVersion]
    # Older than the newest ``keep`` but not deleted, with the reason.
    kept: list[KeptVersion]


class StackFileIn(BaseModel):
    """A file of a stack bundle in a save: its content, or ``keep`` to copy it from ``files_from``."""

    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1, max_length=255)
    content_base64: str | None = None
    # The file of the same path in the stack version ``files_from`` (not sent again).
    keep: bool = False

    @model_validator(mode="after")
    def _content_or_keep(self) -> StackFileIn:
        if (self.content_base64 is None) == (not self.keep):
            raise ValueError(f"{self.path}: give content_base64, or keep: true to copy it from files_from")
        return self


class StackSave(BaseModel):
    """A stack version from the stack builder: services become a Compose file on save.

    Saving under an existing name makes its next version. ``version`` defaults to the latest
    numeric version plus one ("1" for a new stack). Images are pinned to digests on save.
    """

    name: str = Field(min_length=1, max_length=120)
    version: str | None = Field(default=None, max_length=64)
    # Compose project on the device; defaults to the name made safe.
    project_name: str | None = Field(default=None, max_length=255)
    services: list[dict[str, Any]] = Field(min_length=1, max_length=30)
    # ${VAR} values of the Compose file, set for the whole stack.
    env: dict[str, str] = Field(default_factory=dict)
    # ${VAR}s whose values are secrets: given with each Deploy, never stored in the stack.
    secret_env: list[str] = Field(default_factory=list, max_length=100)
    health_check: dict[str, Any] | None = None
    meteorcloud: dict[str, Any] | None = None
    device_type_ids: list[uuid.UUID] = Field(default_factory=list, max_length=_MAX_DEVICE_TYPES)
    description: str | None = Field(default=None, max_length=2000)
    # Files shipped next to compose.yaml; services mount them with "./path:/in/container".
    files: list[StackFileIn] = Field(default_factory=list, max_length=1000)
    # A version of this stack to copy ``keep`` files from.
    files_from: uuid.UUID | None = None
    # README, icon, labelled settings. Fields left out come from README.md and icon.svg in
    # ``files``, then from the stack's newest version.
    page: AppPage | None = None

    @field_validator("name")
    @classmethod
    def _strip_name(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Name must not be blank")
        return cleaned

    @field_validator("version")
    @classmethod
    def _validate_version(cls, value: str | None) -> str | None:
        return None if value is None or not value.strip() else _clean_version(value)

    @field_validator("description")
    @classmethod
    def _strip_description(cls, value: str | None) -> str | None:
        return _clean_description(value)

    @field_validator("device_type_ids")
    @classmethod
    def _distinct_device_types(cls, value: list[uuid.UUID]) -> list[uuid.UUID]:
        return list(dict.fromkeys(value))


class StackWarningResponse(BaseModel):
    code: str
    message: str
    service: str | None = None
    field: str | None = None


class StackPreviewResponse(BaseModel):
    """What a save would store, without saving or contacting a registry (images not pinned yet)."""

    spec: dict[str, Any]
    compose: str
    warnings: list[StackWarningResponse] = Field(default_factory=list)


class StackFileOut(BaseModel):
    """A file of a stack bundle: ``text`` for small UTF-8 files, else only its size and hash."""

    path: str
    size_bytes: int
    sha256: str
    text: str | None = None
    # Imports only: the content, to send back with the save.
    content_base64: str | None = None


class StackFilesResponse(BaseModel):
    files: list[StackFileOut] = Field(default_factory=list)


class StackEnvFile(BaseModel):
    """A .env file found in an import, offered as stack env or secrets instead of a shipped file."""

    path: str
    values: dict[str, str]


class StackImportResponse(BaseModel):
    """An uploaded zip or tar.gz, read: the Compose text (parsed by the builder) and the files."""

    compose_file: str
    compose: str
    files: list[StackFileOut] = Field(default_factory=list)
    env_files: list[StackEnvFile] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class StackSaveResponse(BaseModel):
    artifact: ArtifactResponse
    compose: str
    warnings: list[StackWarningResponse] = Field(default_factory=list)


class StackUpdateOffer(BaseModel):
    """A newer image pushed to the repository of one of a stack's services."""

    service: str
    current_image: str
    current_digest: str | None = None
    # host/namespace/repository:tag and its digest, ready for the stack's next version.
    image: str
    digest: str
    pushed_at: datetime
    # The service's own tag now points to another image.
    tag_moved: bool = False


class SystemdUnitLine(BaseModel):
    """A line of the unit the device installs: ``rewritten`` (``was`` is the uploaded line) or ``added``."""

    text: str
    change: Literal["rewritten", "added"] | None = None
    was: str | None = None


class SystemdFileOut(BaseModel):
    path: str
    size_bytes: int
    executable: bool = False


class SystemdInspectResponse(BaseModel):
    """An uploaded systemd file, read as an upload would read it; nothing is saved.

    ``problems`` would refuse the upload; ``warnings`` would not.
    """

    kind: Literal["unit", "bundle"]
    file_name: str
    unit_path: str | None = None
    unit_name: str | None = None
    app_dir: str | None = None
    data_dir: str | None = None
    unit: str | None = None
    lines: list[SystemdUnitLine] = Field(default_factory=list)
    files: list[SystemdFileOut] = Field(default_factory=list)
    problems: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
