"""Organization-scoped artifact HTTP routes."""

from __future__ import annotations

import json
import uuid
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, File, Form, Query, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import StreamingResponse
from pydantic import ValidationError

from app.artifacts.app_page import AppPage
from app.artifacts.dependencies import ArtifactSvc
from app.artifacts.kinds import ArtifactKind, ArtifactSource
from app.artifacts.models import Artifact
from app.artifacts.schemas import (
    ArtifactCreate,
    ArtifactDownloadLinkResponse,
    ArtifactPackageResponse,
    ArtifactPruneRequest,
    ArtifactPruneResponse,
    ArtifactResponse,
    ArtifactUpdate,
    ArtifactVersionCreate,
    ExternalImageCreate,
    ImageCheck,
    ImageCheckRequest,
    RunningDevice,
    StackFilesResponse,
    StackImportResponse,
    StackPreviewResponse,
    StackSave,
    StackSaveResponse,
    StackUpdateOffer,
    SystemdFileOut,
    SystemdInspectResponse,
    SystemdUnitLine,
)
from app.devices.schemas import Page
from app.identity.dependencies import CurrentUser
from app.ports.storage import StoredObject

router = APIRouter(prefix="/api/v1/organizations/{organization_id}/artifacts", tags=["artifacts"])


@router.get("", response_model=Page[ArtifactResponse])
def list_artifacts(
    organization_id: uuid.UUID,
    current_user: CurrentUser,
    service: ArtifactSvc,
    kind: Annotated[ArtifactKind | None, Query()] = None,
    source: Annotated[ArtifactSource | None, Query()] = None,
    device_type_id: Annotated[uuid.UUID | None, Query()] = None,
    version: Annotated[str | None, Query(max_length=64)] = None,
    type: Annotated[str | None, Query(description="Removed: use kind", include_in_schema=False)] = None,
    version_exact: Annotated[
        bool, Query(description="Match version exactly (case-insensitive) instead of as a substring")
    ] = False,
    search: Annotated[str | None, Query(max_length=120)] = None,
    name: Annotated[
        str | None, Query(max_length=120, description="Exact name: with kind, one artifact's versions")
    ] = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> Page[ArtifactResponse]:
    """Return a filtered artifact page for an organization member."""
    if type is not None:
        # Ignoring it would return every kind.
        raise RequestValidationError(
            [{"loc": ("query", "type"), "msg": "type was renamed to kind", "type": "extra_forbidden"}]
        )
    return service.list_artifacts(
        actor=current_user,
        organization_id=organization_id,
        kind=kind,
        source=source,
        device_type_id=device_type_id,
        version=version,
        version_exact=version_exact,
        search=search,
        name=name,
        page=page,
        page_size=page_size,
    )


@router.get("/packages", response_model=Page[ArtifactPackageResponse])
def list_artifact_packages(
    organization_id: uuid.UUID,
    current_user: CurrentUser,
    service: ArtifactSvc,
    kind: Annotated[ArtifactKind | None, Query()] = None,
    device_type_id: Annotated[uuid.UUID | None, Query()] = None,
    search: Annotated[str | None, Query(max_length=120)] = None,
    name: Annotated[str | None, Query(max_length=120, description="Exact name (case-insensitive)")] = None,
    device_id: Annotated[uuid.UUID | None, Query(description="Only versions that this device's type can run")] = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
) -> Page[ArtifactPackageResponse]:
    """Artifacts grouped by kind and name, with the latest version and how many devices run one."""
    return service.list_packages(
        actor=current_user,
        organization_id=organization_id,
        kind=kind,
        device_type_id=device_type_id,
        device_id=device_id,
        search=search,
        name=name,
        page=page,
        page_size=page_size,
    )


@router.post("", response_model=ArtifactResponse, status_code=201)
def upload_artifact(
    organization_id: uuid.UUID,
    current_user: CurrentUser,
    service: ArtifactSvc,
    file: Annotated[UploadFile, File()],
    name: Annotated[str, Form()],
    version: Annotated[str, Form()],
    kind: Annotated[str, Form()] = ArtifactKind.OS_IMAGE.value,
    spec: Annotated[
        str | None,
        Form(description="JSON object: install defaults for docker, docker_compose and systemd artifacts"),
    ] = None,
    device_type_ids: Annotated[
        list[str] | None,
        Form(description="Device types the artifact is for: repeat the field, or separate with commas"),
    ] = None,
    device_type_id: Annotated[str | None, Form(description="One device type; use device_type_ids")] = None,
    description: Annotated[str | None, Form()] = None,
    metadata: Annotated[str | None, Form(description="JSON object")] = None,
    published: Annotated[bool, Form(description="OS images only: list it in Meteor Imager")] = False,
    keep_logs: Annotated[
        bool, Form(description="systemd bundles: keep what the program prints as logs (errors are always kept)")
    ] = True,
    type: Annotated[str | None, Form(description="Removed: use kind", include_in_schema=False)] = None,
) -> ArtifactResponse:
    """Validate multipart metadata and upload the file for an owner or admin.

    Metadata and spec are JSON objects; no device types means not hardware-specific.
    Raise RequestValidationError for invalid JSON or metadata fields; a spec that does
    not fit the kind, upload and authorization errors propagate from the service.
    """
    if type is not None:
        # Ignoring it would silently upload an os_image.
        raise RequestValidationError(
            [{"loc": ("body", "type"), "msg": "type was renamed to kind", "type": "extra_forbidden"}]
        )
    try:
        parsed_metadata = _json_object_field("metadata", metadata) or {}
        parsed_spec = _json_object_field("spec", spec)
        payload = ArtifactCreate(
            name=name,
            version=version,
            kind=kind,
            spec=parsed_spec,
            # HTML forms send "" for an unselected option.
            device_type_ids=[
                value.strip()
                for field in [*(device_type_ids or []), device_type_id or ""]
                for value in field.split(",")
                if value.strip()
            ],
            description=description,
            metadata=parsed_metadata,
            published=published,
        )
    except ValidationError as exc:
        raise RequestValidationError(
            [{**error, "loc": ("body", *error["loc"])} for error in exc.errors(include_url=False)]
        ) from exc

    return service.upload_artifact(
        actor=current_user,
        organization_id=organization_id,
        payload=payload,
        data=file.file,
        file_name=file.filename,
        content_type=file.content_type,
        declared_size=file.size,
        keep_logs=keep_logs,
    )


@router.post("/images", response_model=ArtifactResponse, status_code=201)
def create_external_image_artifact(
    organization_id: uuid.UUID,
    payload: ExternalImageCreate,
    current_user: CurrentUser,
    service: ArtifactSvc,
) -> ArtifactResponse:
    """Artifact for an image in another registry (e.g. ``nginx:1.27``), pinned by digest when possible."""
    return service.create_external_image(actor=current_user, organization_id=organization_id, payload=payload)


@router.post("/images/check", response_model=list[ImageCheck])
def check_images(
    organization_id: uuid.UUID,
    payload: ImageCheckRequest,
    current_user: CurrentUser,
    service: ArtifactSvc,
) -> list[ImageCheck]:
    """Whether images exist, fit the devices' CPUs, and which ports and data folders they declare."""
    return service.check_images(actor=current_user, organization_id=organization_id, payload=payload)


@router.post("/stacks", response_model=StackSaveResponse, status_code=201)
def save_stack(
    organization_id: uuid.UUID,
    payload: StackSave,
    current_user: CurrentUser,
    service: ArtifactSvc,
) -> StackSaveResponse:
    """Save a stack version from the stack builder: images pinned, Compose file rendered and stored.

    An existing stack name makes its next version. Warnings (secrets in plain text, images that
    could not be pinned) come back with the saved artifact.
    """
    return service.save_stack(actor=current_user, organization_id=organization_id, payload=payload)


@router.post("/stacks/preview", response_model=StackPreviewResponse)
def preview_stack(
    organization_id: uuid.UUID,
    payload: StackSave,
    current_user: CurrentUser,
    service: ArtifactSvc,
) -> StackPreviewResponse:
    """Validate a stack and show the Compose file it renders, without saving it."""
    return service.preview_stack(actor=current_user, organization_id=organization_id, payload=payload)


@router.post("/stacks/import", response_model=StackImportResponse)
def import_stack_archive(
    organization_id: uuid.UUID,
    current_user: CurrentUser,
    service: ArtifactSvc,
    file: Annotated[UploadFile, File(description="A .zip or .tar.gz with compose.yaml and the stack's files")],
) -> StackImportResponse:
    """Read a stack archive for the builder: its Compose text, files and .env values. Nothing is saved."""
    return service.import_stack_archive(
        actor=current_user, organization_id=organization_id, data=file.file, file_name=file.filename
    )


@router.post("/systemd/inspect", response_model=SystemdInspectResponse)
def inspect_systemd_file(
    organization_id: uuid.UUID,
    current_user: CurrentUser,
    service: ArtifactSvc,
    file: Annotated[UploadFile, File(description="A .service file, or a .zip or .tar.gz with the unit and its files")],
    unit_name: Annotated[str | None, Form(description="The spec's unit_name, if it has one")] = None,
    keep_logs: Annotated[bool, Form(description="As for an upload")] = True,
    name: Annotated[str | None, Form(description="The artifact's name: names a unit file's unit")] = None,
) -> SystemdInspectResponse:
    """Read a systemd file as an upload would: its files, the unit the device installs, and its problems.

    Nothing is saved; an upload of the same file is refused when ``problems`` is not empty.
    """
    found = service.inspect_systemd_file(
        actor=current_user,
        organization_id=organization_id,
        data=file.file,
        file_name=file.filename,
        unit_name=unit_name,
        keep_logs=keep_logs,
        artifact_name=name,
    )
    return SystemdInspectResponse(
        kind=found.kind,  # type: ignore[arg-type]  # "unit" or "bundle"
        file_name=found.file_name,
        unit_path=found.unit_path,
        unit_name=found.unit_name,
        app_dir=found.app_dir,
        data_dir=found.data_dir,
        unit=found.unit,
        lines=[SystemdUnitLine.model_validate(vars(line)) for line in found.lines],
        files=[SystemdFileOut.model_validate(item) for item in found.files],
        problems=found.problems,
        warnings=found.warnings,
    )


@router.get("/{artifact_id}/stack-files", response_model=StackFilesResponse)
def stack_files(
    organization_id: uuid.UUID,
    artifact_id: uuid.UUID,
    current_user: CurrentUser,
    service: ArtifactSvc,
) -> StackFilesResponse:
    """The files a stack version ships next to compose.yaml (text for small UTF-8 files)."""
    return service.stack_files(actor=current_user, organization_id=organization_id, artifact_id=artifact_id)


@router.get("/{artifact_id}/page", response_model=AppPage)
def get_app_page(
    organization_id: uuid.UUID,
    artifact_id: uuid.UUID,
    current_user: CurrentUser,
    service: ArtifactSvc,
) -> AppPage:
    """The app page of a version: README, icon, summary, labelled settings and web page port."""
    return service.get_page(actor=current_user, organization_id=organization_id, artifact_id=artifact_id)


@router.put("/{artifact_id}/page", response_model=AppPage)
def set_app_page(
    organization_id: uuid.UUID,
    artifact_id: uuid.UUID,
    payload: AppPage,
    current_user: CurrentUser,
    service: ArtifactSvc,
) -> AppPage:
    """Replace the app page. It is not content: no new version is needed, and later versions copy it."""
    return service.set_page(
        actor=current_user, organization_id=organization_id, artifact_id=artifact_id, page=payload
    )


@router.get("/{artifact_id}/stack-updates", response_model=list[StackUpdateOffer])
def stack_updates(
    organization_id: uuid.UUID,
    artifact_id: uuid.UUID,
    current_user: CurrentUser,
    service: ArtifactSvc,
) -> list[StackUpdateOffer]:
    """Newer images pushed for the stack's services: "Update stack to web:1.5?"."""
    return service.stack_updates(actor=current_user, organization_id=organization_id, artifact_id=artifact_id)


def _json_object_field(field: str, raw: str | None) -> dict | None:
    """Parse an optional multipart field holding a JSON object; RequestValidationError otherwise."""
    if not raw:
        return None
    try:
        value = json.loads(raw)
    except json.JSONDecodeError:
        value = None
    if not isinstance(value, dict):
        raise RequestValidationError(
            [{"loc": ("body", field), "msg": f"{field.capitalize()} must be a JSON object", "type": "json_invalid"}]
        )
    return value


@router.get("/{artifact_id}", response_model=ArtifactResponse)
def get_artifact(
    organization_id: uuid.UUID,
    artifact_id: uuid.UUID,
    current_user: CurrentUser,
    service: ArtifactSvc,
) -> ArtifactResponse:
    """Return artifact metadata after checking organization membership."""
    return service.get_artifact(actor=current_user, organization_id=organization_id, artifact_id=artifact_id)


@router.post("/{artifact_id}/versions", response_model=ArtifactResponse, status_code=201)
def create_artifact_version(
    organization_id: uuid.UUID,
    artifact_id: uuid.UUID,
    payload: ArtifactVersionCreate,
    current_user: CurrentUser,
    service: ArtifactSvc,
) -> ArtifactResponse:
    """New version with this version's content and changed settings, without uploading again."""
    return service.create_version(
        actor=current_user, organization_id=organization_id, artifact_id=artifact_id, payload=payload
    )


@router.patch("/{artifact_id}", response_model=ArtifactResponse)
def update_artifact(
    organization_id: uuid.UUID,
    artifact_id: uuid.UUID,
    payload: ArtifactUpdate,
    current_user: CurrentUser,
    service: ArtifactSvc,
) -> ArtifactResponse:
    """Change an artifact's device types, or show or hide an OS image in Meteor Imager."""
    return service.update_artifact(
        actor=current_user, organization_id=organization_id, artifact_id=artifact_id, payload=payload
    )


@router.get("/{artifact_id}/devices", response_model=list[RunningDevice])
def list_running_devices(
    organization_id: uuid.UUID,
    artifact_id: uuid.UUID,
    current_user: CurrentUser,
    service: ArtifactSvc,
) -> list[RunningDevice]:
    """Devices with any version of this artifact installed, newest Deploy first."""
    return service.running_devices(actor=current_user, organization_id=organization_id, artifact_id=artifact_id)


@router.post("/{artifact_id}/prune", response_model=ArtifactPruneResponse)
def prune_artifact_versions(
    organization_id: uuid.UUID,
    artifact_id: uuid.UUID,
    payload: ArtifactPruneRequest,
    current_user: CurrentUser,
    service: ArtifactSvc,
) -> ArtifactPruneResponse:
    """Delete old versions of this artifact, keeping the newest ``keep``, deployed and published ones."""
    return service.prune_versions(
        actor=current_user,
        organization_id=organization_id,
        artifact_id=artifact_id,
        keep=payload.keep,
        dry_run=payload.dry_run,
        expected_ids=payload.expected_ids,
    )


@router.delete("/{artifact_id}", status_code=204)
def delete_artifact(
    organization_id: uuid.UUID,
    artifact_id: uuid.UUID,
    current_user: CurrentUser,
    service: ArtifactSvc,
    all_versions: Annotated[
        bool, Query(description="Delete every version of this artifact; nothing when one was deployed")
    ] = False,
    expected_count: Annotated[
        int | None,
        Query(ge=1, description="With all_versions: how many versions the user confirmed; 409 when that changed"),
    ] = None,
) -> None:
    """Delete an artifact version, or with ``all_versions`` the whole artifact, returning no body."""
    if all_versions:
        service.delete_all_versions(
            actor=current_user,
            organization_id=organization_id,
            artifact_id=artifact_id,
            expected_count=expected_count,
        )
    else:
        service.delete_artifact(actor=current_user, organization_id=organization_id, artifact_id=artifact_id)


@router.get("/{artifact_id}/download")
def download_artifact(
    organization_id: uuid.UUID,
    artifact_id: uuid.UUID,
    current_user: CurrentUser,
    service: ArtifactSvc,
) -> StreamingResponse:
    """Stream an attachment after checking the user's organization membership."""
    artifact, stored = service.open_download(
        actor=current_user, organization_id=organization_id, artifact_id=artifact_id
    )
    return stream_artifact(artifact, stored)


@router.post("/{artifact_id}/download-link", response_model=ArtifactDownloadLinkResponse)
def create_download_link(
    organization_id: uuid.UUID,
    artifact_id: uuid.UUID,
    current_user: CurrentUser,
    service: ArtifactSvc,
) -> ArtifactDownloadLinkResponse:
    """Issue a temporary download ticket bound to the current user and artifact."""
    return service.create_download_link(actor=current_user, organization_id=organization_id, artifact_id=artifact_id)


@router.post("/{artifact_id}/download")
def download_artifact_with_ticket(
    organization_id: uuid.UUID,
    artifact_id: uuid.UUID,
    ticket: Annotated[str, Form()],
    service: ArtifactSvc,
) -> StreamingResponse:
    """Download with a ticket from a form POST, so browsers can stream without a bearer header."""
    artifact, stored = service.open_download_with_ticket(
        organization_id=organization_id, artifact_id=artifact_id, ticket=ticket
    )
    return stream_artifact(artifact, stored)


def stream_artifact(artifact: Artifact, stored: StoredObject) -> StreamingResponse:
    """Return an attachment stream with byte length and SHA-256 headers.

    Use the artifact's content type before the stored type, disable caching,
    and pass through errors raised while consuming the content iterator.
    """
    return StreamingResponse(
        stored.chunks,
        media_type=artifact.content_type or stored.content_type or "application/octet-stream",
        headers={
            "Content-Length": str(stored.size),
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(artifact.file_name or 'artifact')}",
            "X-Checksum-SHA256": artifact.checksum_sha256 or "",
            "Cache-Control": "no-store",
        },
    )
