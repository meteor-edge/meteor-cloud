"""Artifact business rules: upload, list, download, delete.

The database row is written only after the content is fully stored, so a
listed artifact always has content. If the row cannot be committed, the stored
object is removed again.
"""

from __future__ import annotations

import hashlib
import io
import logging
import re
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, BinaryIO

import jwt
from sqlalchemy import func, select, tuple_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.artifacts import mender
from app.artifacts.app_page import (
    ICON_FILE,
    README_FILE,
    AppPage,
    carried_page,
    fit_page,
    page_from_files,
    previous_page,
    read_page,
    require_fit,
)
from app.artifacts.image_check import (
    ImageFacts,
    architecture,
    check_images,
    no_linux_build,
    platform_architectures,
    runs_on,
)
from app.artifacts.image_digest import DigestResolutionError, parse_reference, resolve_image_digest
from app.artifacts.kinds import (
    ArtifactKind,
    ArtifactSource,
    host_access_problem,
    refuse_removed_kind,
    stack_host_access,
    stack_host_needs,
    unmounted_files,
    validate_artifact_spec,
)
from app.artifacts.models import HUB_SHIPPED, HUB_SLUG, Artifact
from app.artifacts.repository import ArtifactRepository
from app.artifacts.schemas import (
    ArtifactCreate,
    ArtifactDownloadLinkResponse,
    ArtifactPackageResponse,
    ArtifactPruneResponse,
    ArtifactResponse,
    ArtifactUpdate,
    ArtifactVersionCreate,
    ExternalImageCreate,
    ImageCheck,
    ImageCheckRequest,
    KeptVersion,
    PrunedVersion,
    PublicOsImage,
    PublicOsImageDeviceType,
    RunningDevice,
    StackEnvFile,
    StackFileOut,
    StackFilesResponse,
    StackImportResponse,
    StackPreviewResponse,
    StackSave,
    StackSaveResponse,
    StackUpdateOffer,
    StackWarningResponse,
)
from app.artifacts.stack_bundles import (
    BUNDLE_CONTENT_TYPE,
    BUNDLE_FILE_NAME,
    BundleLimits,
    as_text,
    build_bundle,
    check_files,
    decode_content,
    encode_content,
    file_digest,
    manifest,
    read_archive,
    read_bundle,
)
from app.artifacts.stacks import (
    COMPOSE_CONTENT_TYPE,
    COMPOSE_FILE_NAME,
    StackWarning,
    host_network_warnings,
    render_compose,
    secret_warnings,
    unmounted_file_warnings,
)
from app.audit.service import AuditRecorder
from app.authorization.models import MembershipStatus
from app.authorization.platform import is_platform_admin
from app.authorization.service import AuthzService
from app.core.config import Settings, get_settings
from app.core.exceptions import (
    AppError,
    ConflictError,
    ForbiddenError,
    NotFoundError,
    UnauthorizedError,
    ValidationAppError,
)
from app.deployments.models import Deployment
from app.deployments.software_models import DeviceSoftware
from app.devices.models import Device, DeviceType
from app.devices.repository import DeviceRepository, DeviceTypeRepository
from app.devices.schemas import Page
from app.identity.models import User
from app.ports.storage import ObjectStorage, StoredObject, StoredObjectNotFoundError
from app.tenancy.models import OrganizationMembership
from app.tenancy.repository import OrganizationRepository

if TYPE_CHECKING:
    from app.registry.service import StackPusher

logger = logging.getLogger(__name__)

DOWNLOAD_TICKET_TYPE = "artifact_download"
_UNSAFE_FILE_NAME_CHARS = re.compile(r"[^A-Za-z0-9._-]+")


# What the device's helper accepts as a Compose project (agent-go internal/helper/compose.go).
_COMPOSE_PROJECT_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,62}")
# registry_images of a DockerComposeSpec (app/artifacts/kinds.py).
_MAX_STACK_REGISTRY_IMAGES = 20


class ArtifactTooLargeError(AppError):
    def __init__(self, max_bytes: int) -> None:
        """Report an exceeded upload limit in bytes with HTTP status 413."""
        super().__init__(
            "artifact_too_large",
            f"The file exceeds the maximum artifact size of {max_bytes} bytes.",
            status_code=413,
        )


class _HashingReader:
    """File-like wrapper that hashes and counts bytes as storage reads them."""

    def __init__(self, source: BinaryIO, max_bytes: int) -> None:
        """Wrap the source at its current position with an inclusive byte limit."""
        self._source = source
        self._max_bytes = max_bytes
        self._digest = hashlib.sha256()
        self.size = 0

    def read(self, size: int = -1) -> bytes:
        """Read and hash bytes, raising ArtifactTooLargeError above the byte limit.

        Size counts all bytes read, including the chunk that exceeds the limit;
        that chunk is not hashed or returned. Source read errors propagate.
        """
        chunk = self._source.read(size)
        self.size += len(chunk)
        if self.size > self._max_bytes:
            raise ArtifactTooLargeError(self._max_bytes)
        self._digest.update(chunk)
        return chunk

    def hexdigest(self) -> str:
        """Return the SHA-256 hex digest of bytes accepted by read so far."""
        return self._digest.hexdigest()


def safe_file_name(file_name: str | None) -> str:
    """Reduce a client-supplied file name to a safe object-key segment."""
    base = (file_name or "").replace("\\", "/").rsplit("/", 1)[-1]
    cleaned = _UNSAFE_FILE_NAME_CHARS.sub("-", base).strip(".-")
    return cleaned[:200] or "artifact.bin"


def _require_file(artifact: Artifact) -> str:
    """The storage key of a file artifact; ConflictError for an image, which is pulled from its registry."""
    if artifact.source != ArtifactSource.FILE or artifact.storage_key is None:
        raise ConflictError(
            "artifact_has_no_file",
            "This artifact is a container image; devices pull it from its registry, there is no file to download.",
        )
    return artifact.storage_key


def build_storage_key(organization_id: uuid.UUID, artifact_id: uuid.UUID, file_name: str) -> str:
    # IDs, not slugs, so renaming an organization or device type never orphans content.
    """Build an organization/artifact ID path using an already sanitized file name."""
    return f"organizations/{organization_id}/artifacts/{artifact_id}/{file_name}"


class ArtifactService:
    def __init__(self, session: Session, storage: ObjectStorage, settings: Settings | None = None) -> None:
        self.session = session
        self.storage = storage
        self.settings = settings or get_settings()
        self.organizations = OrganizationRepository(session)
        self.artifacts = ArtifactRepository(session)
        self.device_types = DeviceTypeRepository(session)
        self.audit = AuditRecorder(session)
        self.authz = AuthzService(session)
        # Contacts public registries only; replaced in tests.
        self.resolve_digest = resolve_image_digest
        self.look_up_images = check_images
        # This platform's registry client for stacks; None builds the configured one (tests replace it).
        self.container_registry: Any = None

    # ---------------------------------------------------------------- helpers
    def _require_membership(self, organization_id: uuid.UUID, user_id: uuid.UUID) -> OrganizationMembership:
        """Return the active membership or raise NotFoundError (missing org, membership, or inactive)."""
        return self.authz.require_membership(user_id=user_id, organization_id=organization_id)

    def _require_artifact(self, organization_id: uuid.UUID, artifact_id: uuid.UUID) -> Artifact:
        """Return an artifact in the organization or raise NotFoundError."""
        artifact = self.artifacts.get(organization_id=organization_id, artifact_id=artifact_id)
        if artifact is None:
            raise NotFoundError("artifact_not_found", "Artifact was not found.")
        return artifact

    # ------------------------------------------------------------------ reads
    def list_artifacts(
        self,
        *,
        actor: User,
        organization_id: uuid.UUID,
        kind: ArtifactKind | None = None,
        source: ArtifactSource | None = None,
        device_type_id: uuid.UUID | None = None,
        version: str | None = None,
        version_exact: bool = False,
        search: str | None = None,
        name: str | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> Page[ArtifactResponse]:
        """Return a filtered metadata page after checking organization membership.

        Page numbers are one-based. Version and name/file-name search use
        case-insensitive SQL LIKE matching. Raise NotFoundError if the actor
        cannot access the organization; database errors propagate.
        """
        membership = self._require_membership(organization_id, actor.id)
        self.authz.require(membership, "artifact.read")
        items, total = self.artifacts.list_paginated(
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
        return Page[ArtifactResponse](items=self._to_responses(items), total=total, page=page, page_size=page_size)

    def list_packages(
        self,
        *,
        actor: User,
        organization_id: uuid.UUID,
        kind: ArtifactKind | None = None,
        device_type_id: uuid.UUID | None = None,
        device_id: uuid.UUID | None = None,
        search: str | None = None,
        name: str | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> Page[ArtifactPackageResponse]:
        """Artifacts grouped by kind and name, newest upload first, with version and device counts."""
        membership = self._require_membership(organization_id, actor.id)
        self.authz.require(membership, "artifact.read")
        device = None
        if device_id is not None:
            device = DeviceRepository(self.session).get(organization_id=organization_id, device_id=device_id)
            if device is None or not self.authz.check(
                membership, "device.read", device_group_id=device.device_group_id
            ):
                raise NotFoundError("device_not_found", "Device was not found.")
        rows, total = self.artifacts.list_packages(
            organization_id=organization_id,
            kind=kind,
            device_type_id=device_type_id,
            device=device,
            search=search,
            name=name,
            page=page,
            page_size=page_size,
        )
        latest = self._to_responses([artifact for artifact, _, _ in rows])
        devices = self._package_device_counts(organization_id, [(a.kind, a.name) for a, _, _ in rows])
        return Page[ArtifactPackageResponse](
            items=[
                ArtifactPackageResponse(
                    name=artifact.name,
                    kind=artifact.kind,
                    latest=response,
                    version_count=count,
                    all_version_count=every,
                    device_count=devices.get((artifact.kind, artifact.name.lower()), 0),
                )
                for (artifact, count, every), response in zip(rows, latest, strict=True)
            ],
            total=total,
            page=page,
            page_size=page_size,
        )

    def get_artifact(self, *, actor: User, organization_id: uuid.UUID, artifact_id: uuid.UUID) -> ArtifactResponse:
        """Return metadata for an organization member.

        Raise NotFoundError if membership or the artifact is absent;
        database and response validation errors propagate.
        """
        membership = self._require_membership(organization_id, actor.id)
        self.authz.require(membership, "artifact.read")
        artifact = self._require_artifact(organization_id, artifact_id)
        return self._to_responses([artifact])[0]

    def _to_responses(self, artifacts: list[Artifact]) -> list[ArtifactResponse]:
        """Responses with deploy and installed-device counts, two grouped queries in all."""
        ids = [artifact.id for artifact in artifacts]
        deploys = self._deployment_counts(ids)
        devices = self._device_counts(ids)
        responses = []
        for artifact in artifacts:
            response = ArtifactResponse.model_validate(artifact)
            response.deployment_count = deploys.get(artifact.id, 0)
            response.device_count = devices.get(artifact.id, 0)
            responses.append(response)
        return responses

    def _device_counts(self, artifact_ids: list[uuid.UUID]) -> dict[uuid.UUID, int]:
        """How many devices have each artifact installed now."""
        if not artifact_ids:
            return {}
        rows = self.session.execute(
            select(Deployment.artifact_id, func.count(func.distinct(DeviceSoftware.device_id)))
            .join(Deployment, Deployment.id == DeviceSoftware.installed_deployment_id)
            .where(Deployment.artifact_id.in_(artifact_ids))
            .group_by(Deployment.artifact_id)
        ).all()
        return {artifact_id: int(count) for artifact_id, count in rows}

    def _package_device_counts(
        self, organization_id: uuid.UUID, packages: list[tuple[ArtifactKind, str]]
    ) -> dict[tuple[ArtifactKind, str], int]:
        """How many devices have any version of each (kind, name) installed, keyed by lowercase name."""
        if not packages:
            return {}
        lower_name = func.lower(Artifact.name)
        rows = self.session.execute(
            select(Artifact.kind, lower_name, func.count(func.distinct(DeviceSoftware.device_id)))
            .select_from(DeviceSoftware)
            .join(Deployment, Deployment.id == DeviceSoftware.installed_deployment_id)
            .join(Artifact, Artifact.id == Deployment.artifact_id)
            .where(
                Artifact.organization_id == organization_id,
                tuple_(Artifact.kind, lower_name).in_([(kind, name.lower()) for kind, name in packages]),
                Artifact.hub_app.is_(None),
            )
            .group_by(Artifact.kind, lower_name)
        ).all()
        return {(kind, name): int(count) for kind, name, count in rows}

    def _deployment_counts(self, artifact_ids: list[uuid.UUID]) -> dict[uuid.UUID, int]:
        """How many Deploys installed each artifact, in one grouped query."""
        if not artifact_ids:
            return {}
        rows = self.session.execute(
            select(Deployment.artifact_id, func.count())
            .where(Deployment.artifact_id.in_(artifact_ids))
            .group_by(Deployment.artifact_id)
        ).all()
        return {artifact_id: int(count) for artifact_id, count in rows}

    # ----------------------------------------------------------------- upload
    def upload_artifact(
        self,
        *,
        actor: User,
        organization_id: uuid.UUID,
        payload: ArtifactCreate,
        data: BinaryIO,
        file_name: str | None,
        content_type: str | None,
        declared_size: int | None = None,
    ) -> ArtifactResponse:
        """Store content, commit metadata and an audit event, and return metadata.

        Read data from its current position while computing byte size and
        SHA-256. declared_size is only an early size check; the configured
        inclusive byte limit is also enforced during reads. Sanitize file_name.

        Raise ValidationAppError for a spec that does not fit the kind,
        NotFoundError for missing membership or a foreign/missing device
        type, ForbiddenError for a non-manager, ArtifactTooLargeError above the
        limit, ConflictError for a duplicate or database integrity violation,
        and AppError for empty content (422) or storage/read failure (503).
        Other errors creating metadata or committing propagate after rollback
        and attempted object cleanup. Errors refreshing or validating committed
        metadata also propagate. Cleanup failures are suppressed, so objects may
        remain.
        """
        membership = self._require_membership(organization_id, actor.id)
        self.authz.require(membership, "artifact.create")
        if payload.published:
            self.authz.require(membership, "artifact.publish")

        max_bytes = self.settings.artifact_max_upload_bytes
        if declared_size is not None and declared_size > max_bytes:
            raise ArtifactTooLargeError(max_bytes)
        if payload.kind == ArtifactKind.DOCKER_COMPOSE:
            # Stacks replace Compose uploads: the control plane writes the file from services.
            raise ValidationAppError(
                "use_stack_builder",
                "Compose files are no longer uploaded. Build a stack, or paste the Compose file into the "
                "stack builder (POST …/artifacts/stacks).",
            )
        refuse_removed_kind(payload.kind)
        if payload.kind == ArtifactKind.OS_UPDATE:
            data, spec = self._os_update_upload(payload, data)
        else:
            if payload.kind == ArtifactKind.OS_IMAGE:
                prefix, data = mender.peek(data)
                if mender.is_mender_artifact(prefix):
                    raise ValidationAppError(
                        "mender_artifact_is_os_update",
                        "This is a .mender OS update, not an image to flash. Upload it as an OS update "
                        "(Artifacts → OS updates), where it can be deployed.",
                    )
            spec = payload.validated_spec()
        device_types = self._require_device_types(organization_id, payload.device_type_ids)
        # Checked before the (possibly long) upload, and again under a lock when the row is written.
        self._refuse_duplicate(organization_id, payload.device_type_ids, payload.kind, payload.name, payload.version)

        artifact_id = uuid.uuid4()
        stored_name = safe_file_name(file_name)
        key = build_storage_key(organization_id, artifact_id, stored_name)
        reader = _HashingReader(data, max_bytes)
        try:
            self.storage.put(key, reader, content_type=content_type)  # type: ignore[arg-type]
        except ArtifactTooLargeError:
            self._discard_object(key)
            raise
        except Exception as exc:
            self._discard_object(key)
            if reader.size > max_bytes:
                raise ArtifactTooLargeError(max_bytes) from exc
            logger.exception("Artifact upload to object storage failed", extra={"storage_key": key})
            raise AppError(
                "storage_unavailable",
                "The artifact could not be stored. Please try again later.",
                status_code=503,
            ) from exc

        if reader.size == 0:
            self._discard_object(key)
            raise AppError("artifact_empty", "The uploaded file is empty.", status_code=422)

        artifact = Artifact(
            id=artifact_id,
            organization_id=organization_id,
            device_types=device_types,
            name=payload.name,
            version=payload.version,
            kind=payload.kind,
            source=ArtifactSource.FILE,
            spec=spec,
            description=payload.description,
            file_name=stored_name,
            content_type=content_type,
            storage_key=key,
            size_bytes=reader.size,
            checksum_sha256=reader.hexdigest(),
            platforms=[],
            metadata_={k: v for k, v in payload.metadata.items() if k not in (HUB_SLUG, HUB_SHIPPED)},
            created_by_user_id=actor.id,
            published=payload.published,
        )
        try:
            self.artifacts.lock_names(organization_id=organization_id)
            artifact.app_page = carried_page(self.session, organization_id, payload.kind, payload.name, spec)
            self._refuse_duplicate(
                organization_id, payload.device_type_ids, payload.kind, payload.name, payload.version
            )
            self.artifacts.create(artifact)
            self.audit.record(
                actor=actor,
                organization_id=organization_id,
                action="artifact.upload",
                resource_type="artifact",
                resource_id=artifact.id,
                metadata={
                    "name": artifact.name,
                    "version": artifact.version,
                    "kind": artifact.kind.value,
                    "published": artifact.published,
                    "device_type_ids": [str(value) for value in artifact.device_type_ids],
                },
            )
            self.session.commit()
        except IntegrityError as exc:
            self.session.rollback()
            self._discard_object(key)
            raise ConflictError(
                "artifact_exists",
                "An artifact with this name, kind, and version already exists.",
            ) from exc
        except Exception:
            self.session.rollback()
            self._discard_object(key)
            raise
        self.session.refresh(artifact)
        return ArtifactResponse.model_validate(artifact)

    def create_external_image(
        self, *, actor: User, organization_id: uuid.UUID, payload: ExternalImageCreate
    ) -> ArtifactResponse:
        """A docker artifact for an image in another registry, pinned by digest when possible.

        Refuse images of the organization's own registry (a push makes those), references that do
        not parse, and a spec that does not fit (422). When the digest cannot be resolved the
        artifact keeps its tag, unless RELEASE_REQUIRE_IMAGE_DIGESTS refuses it (422).
        """
        membership = self._require_membership(organization_id, actor.id)
        self.authz.require(membership, "artifact.create")
        try:
            reference = parse_reference(payload.image)
        except DigestResolutionError as exc:
            raise ValidationAppError("invalid_image_reference", str(exc)) from exc
        own_host = self.settings.registry_public_host
        if own_host and reference.registry == own_host:
            raise ValidationAppError(
                "use_registry_push",
                "Images in this platform's registry become artifacts when they are pushed.",
            )
        image_ref = f"{reference.name}:{reference.tag}"
        name = payload.name or reference.repository.removeprefix("library/")
        version = payload.version or reference.tag
        try:
            version = ArtifactVersionCreate(version=version).version
        except ValueError as exc:
            raise ValidationAppError("invalid_version", f"Give a version: {reference.tag!r} cannot be one.") from exc
        if len(name) > 120:
            raise ValidationAppError("invalid_name", "Give a name of at most 120 characters.")
        digest = reference.digest or payload.image_digest
        if digest is None and self.settings.release_resolve_image_digests:
            try:
                digest = self.resolve_digest(image_ref)
            except DigestResolutionError as exc:
                if self.settings.release_require_image_digests:
                    raise ValidationAppError(
                        "image_digest_unresolved",
                        f"Could not pin {image_ref} to a digest: {exc} Give image_digest.",
                    ) from exc
                logger.info("Image artifact %s stays pinned by tag: %s", image_ref, exc)
        spec = validate_artifact_spec(ArtifactKind.DOCKER, payload.spec)
        device_types = self._require_device_types(organization_id, payload.device_type_ids)
        artifact = Artifact(
            organization_id=organization_id,
            device_types=device_types,
            name=name,
            version=version,
            kind=ArtifactKind.DOCKER,
            source=ArtifactSource.EXTERNAL_IMAGE,
            spec=spec,
            description=payload.description,
            image_ref=image_ref,
            image_digest=digest,
            size_bytes=0,
            platforms=[],
            metadata_={},
            created_by_user_id=actor.id,
        )
        self.artifacts.lock_names(organization_id=organization_id)
        self._refuse_duplicate(organization_id, payload.device_type_ids, ArtifactKind.DOCKER, name, version)
        if payload.page is None:
            artifact.app_page = carried_page(self.session, organization_id, ArtifactKind.DOCKER, name, spec)
        else:
            before = previous_page(self.session, organization_id, ArtifactKind.DOCKER, name).model_dump()
            page = AppPage.model_validate({**before, **payload.page.model_dump(exclude_unset=True)})
            artifact.app_page = require_fit(page, ArtifactKind.DOCKER, spec).stored()
        self.artifacts.create(artifact)
        self.audit.record(
            actor=actor,
            organization_id=organization_id,
            action="artifact.create",
            resource_type="artifact",
            resource_id=artifact.id,
            metadata={"name": name, "version": version, "image_ref": image_ref, "image_digest": digest},
        )
        self.session.commit()
        self.session.refresh(artifact)
        return self._to_responses([artifact])[0]

    def check_images(
        self, *, actor: User, organization_id: uuid.UUID, payload: ImageCheckRequest
    ) -> list[ImageCheck]:
        """What the registries say about the images of an app being made. Nothing is saved."""
        membership = self._require_membership(organization_id, actor.id)
        self.authz.require(membership, "artifact.create")
        types = self._require_device_types(organization_id, payload.device_type_ids)
        reported = (
            [device_type.architecture for device_type in types]
            if types
            else self.session.scalars(
                select(Device.architecture).where(Device.organization_id == organization_id).distinct()
            ).all()
        )
        wanted = {name for name in map(architecture, reported) if name}
        images = list(dict.fromkeys(image.strip() for image in payload.images))
        own = [image for image in images if self._is_registry_image(image)]
        public = [image for image in images if image not in own and "$" not in image]
        # The lookups take seconds: no transaction stays open meanwhile.
        found = {image: self._own_image_facts(membership, image) for image in own}
        self.session.rollback()
        if self.settings.release_resolve_image_digests:
            found.update(self.look_up_images(public))
        else:
            off = "This installation does not ask registries (RELEASE_RESOLVE_IMAGE_DIGESTS is off)."
            found.update({image: ImageFacts("unknown", off) for image in public})
        checks = []
        for image in images:
            facts = found.get(image) or ImageFacts("unknown", "The image is only known when the app is deployed.")
            built = facts.architectures
            missing = sorted(name for name in wanted if built and not runs_on(name, built))
            checks.append(ImageCheck(image=image, missing_architectures=missing, **vars(facts)))
        return checks

    def _own_image_facts(self, membership: OrganizationMembership, image: str) -> ImageFacts:
        """The same for an image of this platform's registry, from the copy of its tags."""
        from app.registry.models import ContainerImage
        from app.registry.service import namespace_for
        from app.tenancy.models import Organization

        self.authz.require(membership, "image.read")
        organization_id = membership.organization_id
        namespace = namespace_for(self.session, self.session.get(Organization, organization_id))
        name, _, tag = image.removeprefix(f"{self.settings.registry_public_host}/").partition(":")
        own, _, repository = name.partition("/")
        if own != namespace or "@" in image:
            return ImageFacts("unknown", "This image belongs to another namespace of the registry.")
        platforms = self.session.scalar(
            select(ContainerImage.platforms).where(
                ContainerImage.organization_id == organization_id,
                ContainerImage.repository == repository,
                ContainerImage.tag == (tag or "latest"),
            )
        )
        if platforms is None:
            return ImageFacts("missing", f"{repository}:{tag or 'latest'} is not in your registry. Push it first.")
        if problem := no_linux_build(f"{repository}:{tag or 'latest'}", platforms):
            return ImageFacts("missing", problem)
        return ImageFacts("ok", architectures=platform_architectures(platforms))

    def create_version(
        self,
        *,
        actor: User,
        organization_id: uuid.UUID,
        artifact_id: uuid.UUID,
        payload: ArtifactVersionCreate,
    ) -> ArtifactResponse:
        """A new version with the source version's content and changed settings, nothing uploaded.

        The new row points to the same stored object or image, so a 2 GB file is not sent again
        to change a port. Spec and device types are copied unless given; a spec that does not fit
        the kind is refused (422 invalid_artifact_spec). Raise ConflictError when the version
        already exists for one of the device types.
        """
        membership = self._require_membership(organization_id, actor.id)
        self.authz.require(membership, "artifact.create")
        # Held until commit: a delete of the source cannot remove the shared object meanwhile.
        self.artifacts.lock_names(organization_id=organization_id)
        source = self._require_artifact(organization_id, artifact_id)
        refuse_removed_kind(source.kind)
        kind = payload.kind or source.kind
        if kind != source.kind:
            if {kind, source.kind} != {ArtifactKind.DOCKER, ArtifactKind.OS_UPDATE} or (
                source.source != ArtifactSource.REGISTRY_IMAGE
            ):
                raise ValidationAppError(
                    "kind_change_not_allowed",
                    "Only an image in the registry can change kind, between docker and os_update.",
                )
            if "spec" not in payload.model_fields_set:
                raise ValidationAppError("invalid_artifact_spec", f"Give the {kind.value} settings in spec.")
        if "spec" in payload.model_fields_set and (
            (source.spec or {}).get("services") or (payload.spec or {}).get("services")
        ):
            # A stack's file is rendered from its services: a changed spec needs a new file.
            raise ValidationAppError(
                "use_stack_builder",
                "Change a stack in the stack builder (POST …/artifacts/stacks), which renders a new Compose file.",
            )
        spec = (
            validate_artifact_spec(kind, self._version_spec(source, payload.spec))
            if "spec" in payload.model_fields_set
            else source.spec
        )
        type_ids = payload.device_type_ids if payload.device_type_ids is not None else source.device_type_ids
        device_types = self._require_device_types(organization_id, type_ids)
        artifact = Artifact(
            id=uuid.uuid4(),
            organization_id=organization_id,
            device_types=device_types,
            name=source.name,
            version=payload.version,
            kind=kind,
            source=source.source,
            spec=spec,
            description=payload.description,
            file_name=source.file_name,
            content_type=source.content_type,
            storage_key=source.storage_key,
            size_bytes=source.size_bytes,
            checksum_sha256=source.checksum_sha256,
            image_ref=source.image_ref,
            image_digest=source.image_digest,
            platforms=list(source.platforms),
            app_page=fit_page(read_page(source), kind, spec, hub=HUB_SLUG in source.metadata_)[0].stored(),
            # A copy is the user's choice of content, not a registry tag's history: registry pushes of
            # a tag with this version leave it alone (sync_registry_artifact).
            metadata_={
                **{name: value for name, value in source.metadata_.items() if name != HUB_SHIPPED},
                "copied_from": str(source.id),
            },
            created_by_user_id=actor.id,
            # Showing an OS image publicly stays a separate, deliberate step.
            published=False,
        )
        try:
            self._refuse_duplicate(organization_id, type_ids, kind, source.name, payload.version)
            self.artifacts.create(artifact)
            self.audit.record(
                actor=actor,
                organization_id=organization_id,
                action="artifact.version_create",
                resource_type="artifact",
                resource_id=artifact.id,
                metadata={
                    "name": artifact.name,
                    "version": artifact.version,
                    "kind": artifact.kind.value,
                    "from_artifact_id": str(source.id),
                    "from_version": source.version,
                    "device_type_ids": [str(value) for value in type_ids],
                },
            )
            self.session.commit()
        except IntegrityError as exc:
            self.session.rollback()
            raise ConflictError(
                "artifact_exists",
                "An artifact with this name, kind, and version already exists.",
            ) from exc
        self.session.refresh(artifact)
        return self._to_responses([artifact])[0]

    @staticmethod
    def _os_update_upload(payload: ArtifactCreate, data: BinaryIO) -> tuple[BinaryIO, dict[str, Any] | None]:
        """Read a .mender file's header: its artifact_name and board names become the spec.

        Settings given with the upload are kept (commit timeout, minimum agent version, a
        narrower board list); an artifact_name that is not the file's is refused.
        """
        given = dict(payload.spec or {})
        if given.get("engine", "mender") != "mender":
            raise ValidationAppError(
                "kairos_is_a_registry_image",
                "A Kairos OS update is an image in the registry, not an uploaded file: push it, then add "
                "it as an OS update (Artifacts → OS updates → From registry image).",
            )
        prefix, data = mender.peek(data)
        try:
            header = mender.read_header(prefix)
        except mender.MenderError as exc:
            raise ValidationAppError(
                "not_a_mender_artifact",
                f"This file cannot be an OS update: {exc}. Upload the .mender file that mender-convert "
                "made; an image to flash belongs under OS images.",
            ) from exc
        named = given.get("artifact_name")
        if named is not None and named != header.artifact_name:
            raise ValidationAppError(
                "artifact_name_mismatch",
                f"The file is {header.artifact_name}, not {named}. Leave artifact_name out: it is read from the file.",
            )
        given.update(engine="mender", artifact_name=header.artifact_name)
        if not given.get("compatible_device_types") and header.device_types:
            given["compatible_device_types"] = header.device_types
        return data, validate_artifact_spec(ArtifactKind.OS_UPDATE, given)

    @staticmethod
    def _version_spec(source: Artifact, given: dict[str, Any] | None) -> dict[str, Any] | None:
        """The spec of a new version with the source's content: its bundle files are the source's."""
        files = (source.spec or {}).get("files")
        if given is not None and "files" in given and given["files"] != files:
            raise ValidationAppError(
                "invalid_artifact_spec", "files come from the artifact's content; leave them out of the spec."
            )
        if not files:
            return given
        spec = dict(given or {})
        spec["files"] = files
        return spec

    # ----------------------------------------------------------------- stacks
    def _bundle_limits(self) -> BundleLimits:
        return BundleLimits(
            max_bytes=self.settings.stack_bundle_max_bytes,
            max_file_bytes=self.settings.stack_bundle_max_file_bytes,
            max_files=self.settings.stack_bundle_max_files,
        )

    def _read_stack_bundle(self, artifact: Artifact) -> dict[str, bytes]:
        """The files of a saved stack bundle (none for a stack without files)."""
        if not (artifact.spec or {}).get("files"):
            return {}
        stored = self._open(artifact)
        data = b"".join(stored.chunks)
        try:
            return read_bundle(data)
        except Exception as exc:
            raise AppError("invalid_stack_bundle", "The stack's bundle could not be read.", status_code=500) from exc

    def _stack_files(self, organization_id: uuid.UUID, payload: StackSave) -> dict[str, bytes]:
        """The files of a stack being saved: sent content, and ``keep`` files copied from ``files_from``."""
        files: dict[str, bytes] = {}
        kept: dict[str, bytes] | None = None
        for item in payload.files:
            if item.path in files:
                raise ValidationAppError("invalid_stack_bundle", f"{item.path} is listed twice.")
            if item.content_base64 is not None:
                files[item.path] = decode_content(item.path, item.content_base64)
                continue
            if kept is None:
                if payload.files_from is None:
                    raise ValidationAppError(
                        "invalid_stack_bundle", f"{item.path}: keep needs files_from, the version to copy it from."
                    )
                source = self._require_artifact(organization_id, payload.files_from)
                if source.kind != ArtifactKind.DOCKER_COMPOSE or not (source.spec or {}).get("services"):
                    raise ValidationAppError("invalid_stack_bundle", "files_from must be a version of a stack.")
                kept = self._read_stack_bundle(source)
            if item.path not in kept:
                raise ValidationAppError(
                    "invalid_stack_bundle", f"{item.path} is not a file of the version files_from names."
                )
            files[item.path] = kept[item.path]
        check_files(files, self._bundle_limits())
        return files

    def _hub_slug(self, organization_id: uuid.UUID, name: str) -> str | None:
        """The MeteorHub app that stacks of this name are versions of (HUB_SLUG)."""
        return self.session.scalar(
            select(Artifact.metadata_[HUB_SLUG].astext)
            .where(
                Artifact.organization_id == organization_id,
                Artifact.kind == ArtifactKind.DOCKER_COMPOSE,
                func.lower(Artifact.name) == name.lower(),
                Artifact.hub_app.is_(None),
            )
            .order_by(Artifact.created_at.desc())
            .limit(1)
        )

    @staticmethod
    def _built_in_images() -> frozenset[str]:
        from app.hub.catalog import catalog

        return frozenset(s.image for app in catalog().values() for s in app.stack.services if s.platform_image)

    def _shown_in_hub(self, artifacts: list[Artifact]) -> set[uuid.UUID]:
        from app.hub.home import kept_for_hub

        return kept_for_hub(self.session, artifacts)

    def _require_hub_page_access(self, actor: User, artifact: Artifact) -> None:
        """Every organization reads the page of an app that MeteorHub shows."""
        from app.hub.home import shown_in_hub

        if shown_in_hub(self.session, [artifact.id]) and not is_platform_admin(self.session, actor.id):
            raise ForbiddenError(
                "platform_admin_required",
                "MeteorHub shows this version to every organization, so only platform admins change its page. "
                "Save a new version instead.",
            )

    def _lock_hub(self, organization_id: uuid.UUID) -> None:
        """What MeteorHub shows stays as it is until the commit; before any other lock.

        Every version it shows is in its own organization, so the others need not wait.
        """
        from app.hub.home import hub_home, lock_hub

        home = hub_home(self.session)
        if home is not None and home.id == organization_id:
            lock_hub(self.session)

    def _refuse_shown_in_hub(self, artifacts: list[Artifact]) -> None:
        shown = self._shown_in_hub(artifacts)
        if shown:
            versions = ", ".join(item.version for item in artifacts if item.id in shown)
            raise ConflictError(
                "artifact_in_hub",
                f"MeteorHub needs {artifacts[0].name} {versions}: it is shown there (untick Show in MeteorHub first), "
                "or it comes with this version of MeteorCloud.",
            )

    def _stack_with_page(
        self, organization_id: uuid.UUID, payload: StackSave
    ) -> tuple[dict[str, Any], dict[str, bytes], AppPage, list[StackWarning]]:
        """The spec, files and app page of a stack being saved, and warnings about the page.

        README.md and icon.svg next to the Compose file become the page, not files of the devices.
        What neither the save nor its files give comes from the stack's newest version.
        """
        files = self._stack_files(organization_id, payload)
        spec = self._stack_spec(payload, files)
        services = spec["services"]
        # A kept file is no news: a README changed on the page since then stays.
        sent = {item.path for item in payload.files if not item.keep}
        fields, problems = page_from_files({path: data for path, data in files.items() if path in sent})
        given = payload.page.model_dump(exclude_unset=True) if payload.page else {}
        before = previous_page(self.session, organization_id, ArtifactKind.DOCKER_COMPOSE, payload.name)
        page = AppPage.model_validate({**before.model_dump(), **fields, **given})
        if "settings" in given:
            # A setting made a password: the value everyone could read goes.
            passwords = {setting.name for setting in page.settings if setting.type == "password"}
            spec["env"] = {name: value for name, value in (spec.get("env") or {}).items() if name not in passwords}
        hub = self._hub_slug(organization_id, payload.name) is not None
        # Only what this save gives is refused; what an older version gave and does not fit is left out.
        strict = AppPage.model_validate({name: getattr(page, name) for name in given.keys() & {"settings", "web"}})
        require_fit(strict, ArtifactKind.DOCKER_COMPOSE, spec, hub=hub)
        page, unfit = fit_page(page, ArtifactKind.DOCKER_COMPOSE, spec, hub=hub)
        unmounted = set(unmounted_files(services, set(files)))
        # Also a kept file that no service mounts any more, once the page has its text.
        only_page = {
            path
            for field, path in (("readme", README_FILE), ("icon", ICON_FILE))
            if path in unmounted and (field in fields or (path not in sent and getattr(page, field)))
        }
        files = {path: data for path, data in files.items() if path not in only_page}
        # Every Deploy of the stack must give them, through the API too.
        secrets = {setting.name for setting in page.settings if setting.type == "password" and setting.required}
        spec = validate_artifact_spec(
            ArtifactKind.DOCKER_COMPOSE,
            {
                **spec,
                "secret_env": sorted(secrets | set(spec.get("secret_env") or [])),
                "files": manifest(files),
            },
        )
        assert spec is not None
        return spec, files, page, [StackWarning(code="app_page", message=text) for text in problems + unfit]

    def get_page(self, *, actor: User, organization_id: uuid.UUID, artifact_id: uuid.UUID) -> AppPage:
        """The app page of a version (empty when nobody wrote one)."""
        membership = self._require_membership(organization_id, actor.id)
        self.authz.require(membership, "artifact.read")
        return read_page(self._require_artifact(organization_id, artifact_id))

    def set_page(
        self, *, actor: User, organization_id: uuid.UUID, artifact_id: uuid.UUID, page: AppPage
    ) -> AppPage:
        """Replace the app page of a version. Its content and its Deploys stay as they are."""
        membership = self._require_membership(organization_id, actor.id)
        self.authz.require(membership, "artifact.update")
        self._lock_hub(organization_id)
        artifact = self._require_artifact(organization_id, artifact_id)
        self._require_hub_page_access(actor, artifact)
        page = require_fit(page, artifact.kind, artifact.spec, hub=HUB_SLUG in artifact.metadata_)
        before = read_page(artifact).model_dump()
        changed = sorted(field for field, value in page.model_dump().items() if value != before[field])
        if changed:
            artifact.app_page = page.stored()
            self.audit.record(
                actor=actor,
                organization_id=organization_id,
                action="artifact.update",
                resource_type="artifact",
                resource_id=artifact.id,
                metadata={"name": artifact.name, "version": artifact.version, "app_page": changed},
            )
            self.session.commit()
        return page

    def _stack_spec(self, payload: StackSave, files: dict[str, bytes] | None = None) -> dict[str, Any]:
        """The validated, normalized spec of a stack (images not pinned yet)."""
        from app.deployments.install import default_workload_name

        # Compose project names allow no dots or capitals; the device's helper refuses others.
        default = default_workload_name(payload.name).replace(".", "-").strip("-_") or "app"
        project_name = payload.project_name or default
        if not _COMPOSE_PROJECT_RE.fullmatch(project_name):
            raise ValidationAppError(
                "invalid_project_name",
                f"{project_name!r} is not a Compose project name: a-z, 0-9, _ and -, starting with a letter "
                "or digit, at most 63 characters.",
            )
        spec: dict[str, Any] = {
            "project_name": project_name,
            "env": payload.env,
            "services": payload.services,
            "secret_env": payload.secret_env,
            "files": manifest(files or {}),
        }
        if payload.health_check is not None:
            spec["health_check"] = payload.health_check
        if payload.meteorcloud is not None:
            spec["meteorcloud"] = payload.meteorcloud
        validated = validate_artifact_spec(ArtifactKind.DOCKER_COMPOSE, spec)
        assert validated is not None
        return validated

    @staticmethod
    def _check_host_access(spec: dict[str, Any], device_types: list[DeviceType]) -> None:
        """Devices, host paths, host network and privileged mode need device types that allow them."""
        needs = stack_host_needs(spec)
        if not needs:
            return
        if not device_types:
            raise ValidationAppError(
                "host_access_not_allowed",
                "This stack uses the device itself (devices, host paths, host network or privileged mode). "
                "Choose the device types it is for; their settings must allow it.",
            )
        for device_type in device_types:
            problem = host_access_problem(needs, stack_host_access(device_type.capabilities), device_type.name)
            if problem:
                raise ValidationAppError(
                    "host_access_not_allowed", f"{problem} Allow it in the device type's host access settings."
                )

    def _is_registry_image(self, image: str) -> bool:
        host = self.settings.registry_public_host
        return bool(host) and image.startswith(f"{host}/")

    def _pin_stack_images(
        self,
        require_image_read: Callable[[], None],
        organization_id: uuid.UUID,
        spec: dict[str, Any],
        reaches: Callable[[str], bool] | None = None,
        built_in: frozenset[str] = frozenset(),
    ) -> tuple[dict[str, Any], list[StackWarning]]:
        """Every service's image pinned to a digest; registry images also listed in ``registry_images``.

        ``reaches`` limits which of the organization's repositories may be used (a registry token's prefix).
        ``built_in`` are images MeteorHub adds on install, which no registry knows by that name.
        """
        from app.registry.images import RegistryImages

        warnings: list[StackWarning] = []
        registry_images: dict[str, str] = {}
        services = []
        own: RegistryImages | None = None
        # Refused before any pin tag is written: the spec lists at most this many (DockerComposeSpec).
        distinct = {service["image"] for service in spec["services"] if self._is_registry_image(service["image"])}
        if len(distinct) > _MAX_STACK_REGISTRY_IMAGES:
            raise ValidationAppError(
                "invalid_artifact_spec",
                f"The stack uses {len(distinct)} images of this registry; at most {_MAX_STACK_REGISTRY_IMAGES}.",
            )
        for service in spec["services"]:
            service = dict(service)
            image = service["image"]
            if image.removesuffix(":latest") in built_in:
                service.pop("image_digest", None)
            elif self._is_registry_image(image):
                if own is None:
                    require_image_read()
                    own = RegistryImages(self.session, self.settings, self.container_registry)
                try:
                    # The token's repositories are checked before the pin tag is written.
                    full, digest = own.pin_image(
                        organization_id, image, service.get("image_digest"), reaches, allow_hub=True
                    )
                except ForbiddenError as exc:
                    raise ForbiddenError(exc.code, f"{service['name']}: {exc.message}") from exc
                if registry_images.setdefault(full, digest) != digest:
                    raise ValidationAppError(
                        "invalid_artifact_spec", f"{full} is used with two different digests in this stack."
                    )
                service["image"], service["image_digest"] = full, digest
            else:
                try:
                    reference = parse_reference(image)
                except DigestResolutionError as exc:
                    raise ValidationAppError("invalid_image_reference", f"{service['name']}: {exc}") from exc
                tagged = f"{reference.name}:{reference.tag}"
                digest = reference.digest or service.get("image_digest")
                if digest is None and self.settings.release_resolve_image_digests:
                    try:
                        digest = self.resolve_digest(tagged)
                    except DigestResolutionError as exc:
                        if self.settings.release_require_image_digests:
                            raise ValidationAppError(
                                "image_digest_unresolved",
                                f"{service['name']}: could not pin {tagged} to a digest: {exc}",
                            ) from exc
                        warnings.append(
                            StackWarning(
                                code="image_not_pinned",
                                message=f"{service['name']}: {tagged} could not be pinned to a digest and "
                                "devices will pull whatever the tag points to.",
                                service=service["name"],
                                field="image",
                            )
                        )
                service["image"] = tagged
                if digest:
                    service["image_digest"] = digest
                else:
                    service.pop("image_digest", None)
            services.append(service)
        pinned = {**spec, "services": services}
        pinned.pop("registry_images", None)
        if registry_images:
            pinned["registry_images"] = [f"{image}@{digest}" for image, digest in sorted(registry_images.items())]
        return pinned, warnings

    def _next_stack_version(self, organization_id: uuid.UUID, name: str) -> str:
        """The latest whole-number version of the stack plus one, or "1" for a new stack."""
        versions = self.session.scalars(
            select(Artifact.version).where(
                Artifact.organization_id == organization_id,
                Artifact.kind == ArtifactKind.DOCKER_COMPOSE,
                func.lower(Artifact.name) == name.lower(),
            )
        ).all()
        numbers = [int(value) for value in versions if value.isdigit()]
        if versions and not numbers:
            raise ValidationAppError(
                "version_required",
                f"{name} has no whole-number versions to count up from. Give a version.",
            )
        return str(max(numbers, default=0) + 1)

    @staticmethod
    def _warning_responses(warnings: list[StackWarning]) -> list[StackWarningResponse]:
        return [
            StackWarningResponse(code=item.code, message=item.message, service=item.service, field=item.field)
            for item in warnings
        ]

    def preview_stack(self, *, actor: User, organization_id: uuid.UUID, payload: StackSave) -> StackPreviewResponse:
        """Validate a stack and render its Compose file without saving or contacting a registry."""
        membership = self._require_membership(organization_id, actor.id)
        self.authz.require(membership, "artifact.read")
        spec, _, _, page_warnings = self._stack_with_page(organization_id, payload)
        return StackPreviewResponse(
            spec=spec,
            compose=render_compose(spec),
            warnings=self._warning_responses(
                secret_warnings(spec) + host_network_warnings(spec) + unmounted_file_warnings(spec) + page_warnings
            ),
        )

    def stack_files(self, *, actor: User, organization_id: uuid.UUID, artifact_id: uuid.UUID) -> StackFilesResponse:
        """The files of a stack version, for the builder's Files tab (text for small UTF-8 files)."""
        membership = self._require_membership(organization_id, actor.id)
        self.authz.require(membership, "artifact.read")
        artifact = self._require_artifact(organization_id, artifact_id)
        if artifact.kind != ArtifactKind.DOCKER_COMPOSE:
            raise ValidationAppError("not_a_stack", "Only stacks have files.")
        files = self._read_stack_bundle(artifact)
        return StackFilesResponse(
            files=[
                StackFileOut(path=path, size_bytes=len(data), sha256=file_digest(data), text=as_text(data))
                for path, data in sorted(files.items())
            ]
        )

    def import_stack_archive(
        self, *, actor: User, organization_id: uuid.UUID, data: BinaryIO, file_name: str | None
    ) -> StackImportResponse:
        """Read an uploaded zip or tar.gz for the builder; nothing is saved."""
        membership = self._require_membership(organization_id, actor.id)
        self.authz.require(membership, "artifact.create")
        limits = self._bundle_limits()
        content = data.read(limits.max_bytes + 1)
        bundle = read_archive(content, file_name, limits)
        return StackImportResponse(
            compose_file=bundle.compose_file,
            compose=bundle.compose,
            files=[
                StackFileOut(
                    path=path,
                    size_bytes=len(item),
                    sha256=file_digest(item),
                    text=as_text(item),
                    content_base64=encode_content(item),
                )
                for path, item in sorted(bundle.files.items())
            ],
            env_files=[StackEnvFile(path=path, values=values) for path, values in sorted(bundle.env_files.items())],
            warnings=bundle.warnings,
        )

    def save_stack(self, *, actor: User, organization_id: uuid.UUID, payload: StackSave) -> StackSaveResponse:
        """Save a stack version: pin its images, render and store its Compose file, make the artifact.

        Saving under an existing stack's name makes its next version. Raise ValidationAppError for
        services that do not validate or images that cannot be pinned, ConflictError for a version
        that exists, AppError (503) when storage or the registry is down.
        """
        membership = self._require_membership(organization_id, actor.id)
        self.authz.require(membership, "artifact.create")
        return self._save_stack(
            organization_id,
            payload,
            actor=actor,
            created_by=actor.id,
            require_image_read=lambda: self.authz.require(membership, "image.read"),
        )

    def save_stack_with_token(self, pusher: StackPusher, payload: StackSave) -> StackSaveResponse:
        """`meteorcli stack push`: a stack registry token saves the next version (checked by the registry)."""
        return self._save_stack(
            pusher.organization_id,
            payload,
            actor=None,
            created_by=pusher.user_id,
            require_image_read=lambda: None,  # a stack token pulls the organization's images
            reaches=pusher.reaches,
            via_token=pusher.token_id,
        )

    def latest_stack(self, pusher: StackPusher, name: str) -> ArtifactResponse:
        """The newest version of a stack, for `meteorcli stack get` and `stack push --set`."""
        artifact = self.session.scalar(
            select(Artifact)
            .where(
                Artifact.organization_id == pusher.organization_id,
                Artifact.kind == ArtifactKind.DOCKER_COMPOSE,
                func.lower(Artifact.name) == name.lower(),
                Artifact.spec["services"].isnot(None),
                Artifact.hub_app.is_(None),
            )
            .order_by(Artifact.created_at.desc())
            .limit(1)
        )
        if artifact is None:
            raise NotFoundError("stack_not_found", f"There is no stack named {name}.")
        return self._to_responses([artifact])[0]

    def list_stacks(self, pusher: StackPusher) -> list[ArtifactResponse]:
        """The newest version of each stack, for `meteorcli stack ls`."""
        rows = self.session.scalars(
            select(Artifact)
            .where(
                Artifact.organization_id == pusher.organization_id,
                Artifact.kind == ArtifactKind.DOCKER_COMPOSE,
                Artifact.spec["services"].isnot(None),
                Artifact.hub_app.is_(None),
            )
            .order_by(func.lower(Artifact.name), Artifact.created_at.desc())
        ).all()
        newest: dict[str, Artifact] = {}
        for row in rows:
            newest.setdefault(row.name.lower(), row)
        return self._to_responses(list(newest.values())[:500])

    def _save_stack(
        self,
        organization_id: uuid.UUID,
        payload: StackSave,
        *,
        actor: User | None,
        created_by: uuid.UUID | None,
        require_image_read: Callable[[], None],
        reaches: Callable[[str], bool] | None = None,
        via_token: uuid.UUID | None = None,
    ) -> StackSaveResponse:
        spec, files, page, page_warnings = self._stack_with_page(organization_id, payload)
        device_types = self._require_device_types(organization_id, payload.device_type_ids)
        hub_slug = self._hub_slug(organization_id, payload.name)
        if hub_slug is None:  # MeteorHub checks the device it installs on
            self._check_host_access(spec, device_types)
        spec, warnings = self._pin_stack_images(
            require_image_read, organization_id, spec, reaches, self._built_in_images() if hub_slug else frozenset()
        )
        # Again with the pinned images: a deploy validates the same spec.
        spec = validate_artifact_spec(ArtifactKind.DOCKER_COMPOSE, spec) or spec
        warnings = (
            secret_warnings(spec)
            + host_network_warnings(spec)
            + unmounted_file_warnings(spec)
            + page_warnings
            + warnings
        )
        compose = render_compose(spec)
        # A stack with files is a zip bundle (compose.yaml and the files); devices unpack it.
        if files:
            data, file_name, content_type = build_bundle(compose, files), BUNDLE_FILE_NAME, BUNDLE_CONTENT_TYPE
        else:
            data, file_name, content_type = compose.encode(), COMPOSE_FILE_NAME, COMPOSE_CONTENT_TYPE

        self.artifacts.lock_names(organization_id=organization_id)
        version = payload.version or self._next_stack_version(organization_id, payload.name)
        self._refuse_duplicate(
            organization_id, payload.device_type_ids, ArtifactKind.DOCKER_COMPOSE, payload.name, version
        )
        artifact_id = uuid.uuid4()
        key = build_storage_key(organization_id, artifact_id, file_name)
        try:
            self.storage.put(key, io.BytesIO(data), content_type=content_type)
        except Exception as exc:
            self._discard_object(key)
            logger.exception("Stack upload to object storage failed", extra={"storage_key": key})
            raise AppError(
                "storage_unavailable", "The stack could not be stored. Please try again later.", status_code=503
            ) from exc
        artifact = Artifact(
            id=artifact_id,
            organization_id=organization_id,
            device_types=device_types,
            name=payload.name,
            version=version,
            kind=ArtifactKind.DOCKER_COMPOSE,
            source=ArtifactSource.FILE,
            spec=spec,
            description=payload.description,
            file_name=file_name,
            content_type=content_type,
            storage_key=key,
            size_bytes=len(data),
            checksum_sha256=hashlib.sha256(data).hexdigest(),
            platforms=[],
            metadata_={
                "stack": True,
                **({"bundle": True} if files else {}),
                **({HUB_SLUG: hub_slug} if hub_slug else {}),
            },
            app_page=page.stored(),
            created_by_user_id=created_by,
        )
        try:
            self.artifacts.create(artifact)
            self.audit.record(
                actor=actor,
                organization_id=organization_id,
                action="artifact.stack_save",
                resource_type="artifact",
                resource_id=artifact.id,
                metadata={
                    "name": artifact.name,
                    "version": artifact.version,
                    "services": [service["name"] for service in spec["services"]],
                    **({"files": len(files)} if files else {}),
                    "device_type_ids": [str(value) for value in payload.device_type_ids],
                    **({"registry_token_id": str(via_token)} if via_token else {}),
                },
            )
            self.session.commit()
        except IntegrityError as exc:
            self.session.rollback()
            self._discard_object(key)
            raise ConflictError("artifact_exists", "This stack version already exists.") from exc
        except Exception:
            self.session.rollback()
            self._discard_object(key)
            raise
        self.session.refresh(artifact)
        return StackSaveResponse(
            artifact=self._to_responses([artifact])[0],
            compose=compose,
            warnings=self._warning_responses(warnings),
        )

    def stack_updates(
        self, *, actor: User, organization_id: uuid.UUID, artifact_id: uuid.UUID
    ) -> list[StackUpdateOffer]:
        """Images pushed after the ones a stack version pins, newest per service.

        Only images of this platform's registry are looked at; others have no push history here.
        """
        from app.registry.catalog import PIN_PREFIX
        from app.registry.models import ContainerImage
        from app.registry.service import namespace_for
        from app.tenancy.models import Organization

        membership = self._require_membership(organization_id, actor.id)
        self.authz.require(membership, "artifact.read")
        artifact = self._require_artifact(organization_id, artifact_id)
        services = (artifact.spec or {}).get("services") or []
        if artifact.kind != ArtifactKind.DOCKER_COMPOSE or not self.authz.has_permission(membership, "image.read"):
            return []
        host = self.settings.registry_public_host
        prefix = f"{host}/{namespace_for(self.session, self.session.get(Organization, organization_id))}/"
        offers: list[StackUpdateOffer] = []
        for service in services:
            image, digest = service.get("image", ""), service.get("image_digest")
            if not host or not image.startswith(prefix):
                continue
            repository, _, tag = image.removeprefix(prefix).rpartition(":")
            rows = self.session.scalars(
                select(ContainerImage).where(
                    ContainerImage.organization_id == organization_id,
                    ContainerImage.repository == repository,
                    ContainerImage.tag.notlike(f"{PIN_PREFIX}%"),
                )
            ).all()
            pinned_at = min((row.pushed_at for row in rows if row.digest == digest), default=None)
            # The service's own tag moving to other content is always offered. Other tags count
            # when pushed after the pinned image; that time is only known while a tag still points
            # at it, and a later alias of it must not hide the tag that moved before.
            newer = [
                row
                for row in rows
                if row.digest != digest and (row.tag == tag or (pinned_at is not None and row.pushed_at > pinned_at))
            ]
            if not newer:
                continue
            best = max(newer, key=lambda row: (row.pushed_at, row.tag))
            offers.append(
                StackUpdateOffer(
                    service=service["name"],
                    current_image=image,
                    current_digest=digest,
                    image=f"{prefix}{repository}:{best.tag}",
                    digest=best.digest,
                    pushed_at=best.pushed_at,
                    tag_moved=best.tag == tag,
                )
            )
        self.session.commit()  # a namespace may have been claimed
        return offers

    # ----------------------------------------------------------------- delete
    def update_artifact(
        self, *, actor: User, organization_id: uuid.UUID, artifact_id: uuid.UUID, payload: ArtifactUpdate
    ) -> ArtifactResponse:
        """Change the device types, or show or hide an OS image in Meteor Imager (the public OS image list)."""
        membership = self._require_membership(organization_id, actor.id)
        self.authz.require(membership, "artifact.update")
        if payload.published is not None:
            self.authz.require(membership, "artifact.publish")
            # A prune holds this lock while it picks versions: a publish waits for it, or comes first.
            self.artifacts.lock_names(organization_id=organization_id)
        artifact = self._require_artifact(organization_id, artifact_id)
        if payload.published and artifact.kind != ArtifactKind.OS_IMAGE:
            raise AppError(
                "artifact_not_publishable",
                "Only OS images can be shown in Meteor Imager.",
                status_code=422,
            )
        changes: dict[str, Any] = {}
        if payload.device_type_ids is not None and set(payload.device_type_ids) != set(artifact.device_type_ids):
            device_types = self._require_device_types(organization_id, payload.device_type_ids)
            self.artifacts.lock_names(organization_id=organization_id)
            self._refuse_duplicate(
                organization_id,
                payload.device_type_ids,
                artifact.kind,
                artifact.name,
                artifact.version,
                exclude_id=artifact.id,
            )
            artifact.device_types = device_types
            changes["device_type_ids"] = [str(value) for value in payload.device_type_ids]
        if payload.published is not None and artifact.published != payload.published:
            artifact.published = payload.published
            changes["published"] = payload.published
        if changes:
            self.audit.record(
                actor=actor,
                organization_id=organization_id,
                action="artifact.update",
                resource_type="artifact",
                resource_id=artifact.id,
                metadata={"name": artifact.name, "version": artifact.version, **changes},
            )
            self.session.commit()
            self.session.refresh(artifact)
        return self._to_responses([artifact])[0]

    def _require_device_types(self, organization_id: uuid.UUID, type_ids: list[uuid.UUID]) -> list[DeviceType]:
        """The organization's device types with these IDs, or NotFoundError if one is missing or foreign."""
        if not type_ids:
            return []
        by_id = {item.id: item for item in self.device_types.list(organization_id=organization_id)}
        if any(type_id not in by_id for type_id in type_ids):
            raise NotFoundError("device_type_not_found", "Device type was not found.")
        return [by_id[type_id] for type_id in type_ids]

    def _refuse_duplicate(
        self,
        organization_id: uuid.UUID,
        device_type_ids: list[uuid.UUID],
        kind: ArtifactKind,
        name: str,
        version: str,
        *,
        exclude_id: uuid.UUID | None = None,
    ) -> None:
        if self.artifacts.find_duplicate(
            organization_id=organization_id,
            device_type_ids=device_type_ids,
            kind=kind,
            name=name,
            version=version,
            exclude_id=exclude_id,
        ):
            raise ConflictError(
                "artifact_exists",
                "An artifact with this name, kind, and version already exists for one of these device types."
                if device_type_ids
                else "An artifact with this name, kind, and version already exists.",
            )

    # ---------------------------------------------------- public (Meteor Imager)
    def list_public_os_images(self) -> list[PublicOsImage]:
        """OS images an owner or admin published; no login, every organization."""
        return [
            PublicOsImage(
                id=artifact.id,
                name=artifact.name,
                version=artifact.version,
                description=artifact.description,
                device_type=", ".join(item.name for item in artifact.device_types) or None,
                device_types=[PublicOsImageDeviceType.model_validate(item) for item in artifact.device_types],
                file_name=artifact.file_name or "",
                content_type=artifact.content_type,
                size_bytes=artifact.size_bytes,
                checksum_sha256=artifact.checksum_sha256 or "",
                created_at=artifact.created_at,
                download_url=f"/api/v1/os-images/{artifact.id}/download",
            )
            for artifact in self.artifacts.list_published_os_images()
        ]

    def open_public_os_image(self, artifact_id: uuid.UUID) -> tuple[Artifact, StoredObject]:
        """Open a published OS image; anything else is not found, so IDs reveal nothing."""
        artifact = self.artifacts.get_published_os_image(artifact_id)
        if artifact is None:
            raise NotFoundError("os_image_not_found", "OS image was not found.")
        return artifact, self._open(artifact)

    def delete_artifact(self, *, actor: User, organization_id: uuid.UUID, artifact_id: uuid.UUID) -> None:
        """Commit metadata deletion and an audit event, then attempt object deletion.

        Raise NotFoundError for missing membership or artifact and ForbiddenError
        for a non-manager. Database errors propagate; object deletion errors
        are suppressed and may leave orphaned content.
        """
        membership = self._require_membership(organization_id, actor.id)
        self.authz.require(membership, "artifact.delete")
        # Other versions made with a changed spec may still use the same object; the lock
        # keeps a new one from being made from this artifact until the delete commits.
        self._lock_hub(organization_id)
        self.artifacts.lock_names(organization_id=organization_id)
        artifact = self._require_artifact(organization_id, artifact_id)
        self._refuse_shown_in_hub([artifact])
        key = None if self.artifacts.others_share_content(artifact) else artifact.storage_key
        self.audit.record(
            actor=actor,
            organization_id=organization_id,
            action="artifact.delete",
            resource_type="artifact",
            resource_id=artifact.id,
            metadata={"name": artifact.name, "version": artifact.version},
        )
        try:
            self.artifacts.delete(artifact)
            self.session.commit()
        except IntegrityError as exc:
            self.session.rollback()
            raise ConflictError(
                "artifact_in_use",
                "This artifact version was deployed; it is kept so the deploy history and rollbacks can use it.",
            ) from exc
        # Metadata is gone first so the artifact can never be listed without content.
        if key is not None:
            self._discard_object(key)

    def delete_all_versions(
        self,
        *,
        actor: User,
        organization_id: uuid.UUID,
        artifact_id: uuid.UUID,
        expected_count: int | None = None,
    ) -> None:
        """Delete every version of the artifact (same kind and name), or none.

        Raise ConflictError (``artifact_in_use``) when a version was deployed: deploy history and
        rollbacks use it. ``expected_count`` is how many versions the user confirmed: when another
        number exists now (one was saved since), nothing is deleted (``artifact_versions_changed``).
        Stored objects go once no other artifact uses them.
        """
        membership = self._require_membership(organization_id, actor.id)
        self.authz.require(membership, "artifact.delete")
        # Before anything is read, as in prune: no version can be added meanwhile.
        self._lock_hub(organization_id)
        self.artifacts.lock_names(organization_id=organization_id)
        artifact = self._require_artifact(organization_id, artifact_id)
        versions = self._package_versions(artifact)
        if expected_count is not None and len(versions) != expected_count:
            raise ConflictError(
                "artifact_versions_changed",
                f"{artifact.name} has {len(versions)} versions now, not {expected_count}; nothing was deleted. "
                "Look at them again before deleting.",
            )
        self._refuse_shown_in_hub(versions)
        counts = self._deployment_counts([item.id for item in versions])
        deployed = [item.version for item in versions if counts.get(item.id)]
        if deployed:
            raise ConflictError(
                "artifact_in_use",
                f"{artifact.name} has deployed versions ({', '.join(deployed)}); they are kept so the deploy "
                "history and rollbacks can use them. Delete the other versions one by one, or prune them.",
            )
        doomed = {item.id for item in versions}
        keys = {
            item.storage_key
            for item in versions
            if item.storage_key and all(other.id in doomed for other in self._sharing(item))
        }
        names = [item.version for item in versions]
        try:
            # Each delete flushes: a Deploy that started meanwhile fails here or at the commit.
            for item in versions:
                self.artifacts.delete(item)
            self.audit.record(
                actor=actor,
                organization_id=organization_id,
                action="artifact.delete",
                resource_type="artifact",
                resource_id=artifact.id,
                metadata={"name": artifact.name, "kind": artifact.kind.value, "deleted_versions": names},
            )
            self.session.commit()
        except IntegrityError as exc:
            # A Deploy of one of them started meanwhile.
            self.session.rollback()
            raise ConflictError("artifact_in_use", "A version was deployed meanwhile; nothing was deleted.") from exc
        for key in sorted(keys):
            self._discard_object(key)

    def _package_versions(self, artifact: Artifact) -> list[Artifact]:
        """All versions of the artifact (same kind, name case-insensitive), newest first.

        A MeteorHub stack is never a version of an uploaded artifact with the same name.
        """
        return list(
            self.session.scalars(
                select(Artifact)
                .where(
                    Artifact.organization_id == artifact.organization_id,
                    Artifact.kind == artifact.kind,
                    func.lower(Artifact.name) == artifact.name.lower(),
                    Artifact.hub_app.is_not_distinct_from(artifact.hub_app),
                )
                .order_by(Artifact.created_at.desc(), Artifact.version.desc())
            )
        )

    def running_devices(
        self, *, actor: User, organization_id: uuid.UUID, artifact_id: uuid.UUID
    ) -> list[RunningDevice]:
        """Devices with any version of this artifact installed, newest Deploy first.

        Group-scoped members only see devices in their groups.
        """
        membership = self._require_membership(organization_id, actor.id)
        self.authz.require(membership, "artifact.read")
        artifact = self._require_artifact(organization_id, artifact_id)
        rows = self.session.execute(
            select(Device, DeviceSoftware, Deployment, Artifact)
            .select_from(DeviceSoftware)
            .join(Device, Device.id == DeviceSoftware.device_id)
            .join(Deployment, Deployment.id == DeviceSoftware.installed_deployment_id)
            .join(Artifact, Artifact.id == Deployment.artifact_id)
            .where(
                Artifact.organization_id == organization_id,
                Artifact.kind == artifact.kind,
                func.lower(Artifact.name) == artifact.name.lower(),
                Artifact.hub_app.is_not_distinct_from(artifact.hub_app),
            )
            .order_by(Deployment.created_at.desc(), Device.name)
        ).all()
        return [
            RunningDevice(
                device_id=device.id,
                device_name=device.name,
                artifact_id=version.id,
                version=version.version,
                workload_key=software.workload_key,
                deployment_id=deployment.id,
                deployment_name=deployment.name,
                deployed_at=deployment.created_at,
            )
            for device, software, deployment, version in rows
            if self.authz.allows_device_group(membership, device.device_group_id)
        ]

    def prune_versions(
        self,
        *,
        actor: User,
        organization_id: uuid.UUID,
        artifact_id: uuid.UUID,
        keep: int,
        dry_run: bool,
        expected_ids: list[uuid.UUID] | None = None,
    ) -> ArtifactPruneResponse:
        """Delete versions older than the newest ``keep``, except those that must stay.

        Deployed versions stay (deploy history and rollbacks use them), and so do OS images
        shown in Meteor Imager. ``dry_run`` only lists what would happen. With ``expected_ids``
        (what a preview listed) a real run deletes exactly those, or nothing when they changed.
        """
        membership = self._require_membership(organization_id, actor.id)
        self.authz.require(membership, "artifact.delete")
        if not dry_run:
            # Before anything is read: uploads and publishing take this lock too, so the versions
            # and their published flags below are the committed ones and stay so until commit.
            self._lock_hub(organization_id)
            self.artifacts.lock_names(organization_id=organization_id)
        artifact = self._require_artifact(organization_id, artifact_id)
        older = self._package_versions(artifact)[keep:]
        deployed = self._deployment_counts([item.id for item in older])
        in_hub = self._shown_in_hub(older)
        deleted: list[PrunedVersion] = []
        kept: list[KeptVersion] = []
        for item in older:
            reason = (
                "deployed"
                if deployed.get(item.id)
                else "published"
                if item.published
                else "in_hub"
                if item.id in in_hub
                else None
            )
            if reason is not None:
                kept.append(KeptVersion(id=item.id, version=item.version, created_at=item.created_at, reason=reason))
            else:
                deleted.append(PrunedVersion(id=item.id, version=item.version, created_at=item.created_at))
        doomed = {item.id for item in deleted}
        if not dry_run and expected_ids is not None and doomed != set(expected_ids):
            raise ConflictError(
                "prune_preview_changed",
                "The versions to delete changed since the preview; nothing was deleted. Check again.",
            )
        if dry_run or not deleted:
            return ArtifactPruneResponse(dry_run=dry_run, deleted=deleted, kept=kept)

        keys: list[str] = []
        for item in older:
            if item.id not in doomed:
                continue
            # The stored object goes only when no remaining version uses it.
            if item.storage_key and all(other.id in doomed for other in self._sharing(item)):
                keys.append(item.storage_key)
            self.artifacts.delete(item)
        self.audit.record(
            actor=actor,
            organization_id=organization_id,
            action="artifact.prune",
            resource_type="artifact",
            resource_id=artifact.id,
            metadata={
                "name": artifact.name,
                "kind": artifact.kind.value,
                "keep": keep,
                "deleted_versions": [item.version for item in deleted],
            },
        )
        try:
            self.session.commit()
        except IntegrityError as exc:
            # A Deploy of one of them started meanwhile.
            self.session.rollback()
            raise ConflictError("artifact_in_use", "A version was deployed meanwhile; nothing was deleted.") from exc
        for key in sorted(set(keys)):
            self._discard_object(key)
        return ArtifactPruneResponse(dry_run=False, deleted=deleted, kept=kept)

    def _sharing(self, artifact: Artifact) -> list[Artifact]:
        """Other artifacts stored under the same object."""
        if not artifact.storage_key:
            return []
        return list(
            self.session.scalars(
                select(Artifact).where(Artifact.storage_key == artifact.storage_key, Artifact.id != artifact.id)
            )
        )

    def _discard_object(self, key: str) -> None:
        """Attempt object deletion, suppressing storage errors that may leave an orphan."""
        try:
            self.storage.delete(key)
        except Exception:
            logger.warning("Could not delete artifact object; it is orphaned", extra={"storage_key": key})

    # --------------------------------------------------------------- download
    def open_download(
        self, *, actor: User, organization_id: uuid.UUID, artifact_id: uuid.UUID
    ) -> tuple[Artifact, StoredObject]:
        """Return metadata and an open content stream for an organization member.

        Raise NotFoundError for missing membership, artifact, or stored content,
        and AppError (503) for other errors opening storage. Database errors and
        later stream-read errors propagate.
        """
        membership = self._require_membership(organization_id, actor.id)
        self.authz.require(membership, "artifact.read")
        artifact = self._require_artifact(organization_id, artifact_id)
        return artifact, self._open(artifact)

    def open_content(self, *, organization_id: uuid.UUID, artifact_id: uuid.UUID) -> tuple[Artifact, StoredObject]:
        """Open artifact bytes for an already-authorized caller (e.g. agent download)."""
        artifact = self._require_artifact(organization_id, artifact_id)
        return artifact, self._open(artifact)

    def presigned_download(self, *, organization_id: uuid.UUID, artifact_id: uuid.UUID) -> tuple[Artifact, str | None]:
        """The artifact and a short-lived storage URL for an already-authorized caller.

        The URL is None when the content has to be streamed (filesystem storage, a
        bucket devices cannot reach, or signing failed).
        """
        artifact = self._require_artifact(organization_id, artifact_id)
        storage_key = _require_file(artifact)
        presign = getattr(self.storage, "presigned_get_url", None)
        if presign is None:
            return artifact, None
        try:
            url = presign(
                storage_key,
                expires_in=self.settings.artifact_download_url_ttl_seconds,
                file_name=artifact.file_name,
            )
        except Exception:
            logger.exception("Could not presign an artifact download; streaming it instead")
            return artifact, None
        return artifact, url

    def create_download_link(
        self, *, actor: User, organization_id: uuid.UUID, artifact_id: uuid.UUID
    ) -> ArtifactDownloadLinkResponse:
        """Return a relative download URL and its UTC expiry for a member.

        The ticket is bound to the actor, organization, and artifact; its lifetime
        is configured in seconds. This does not check stored content. Raise
        NotFoundError for absent membership or artifact; database and signing
        errors propagate.
        """
        membership = self._require_membership(organization_id, actor.id)
        self.authz.require(membership, "artifact.read")
        artifact = self._require_artifact(organization_id, artifact_id)
        _require_file(artifact)
        expires_at = datetime.now(UTC) + timedelta(seconds=self.settings.artifact_download_link_ttl_seconds)
        # No "sub" claim: the ticket must never be accepted as a user access token.
        ticket = jwt.encode(
            {
                "typ": DOWNLOAD_TICKET_TYPE,
                "uid": str(actor.id),
                "oid": str(organization_id),
                "aid": str(artifact.id),
                "exp": expires_at,
            },
            self.settings.jwt_secret_key,
            algorithm=self.settings.jwt_algorithm,
        )
        self.audit.record(
            actor=actor,
            organization_id=organization_id,
            action="artifact.download_link.create",
            resource_type="artifact",
            resource_id=artifact.id,
            metadata={"name": artifact.name, "expires_at": expires_at.isoformat()},
        )
        self.session.commit()
        return ArtifactDownloadLinkResponse(
            url=f"/api/v1/organizations/{organization_id}/artifacts/{artifact.id}/download",
            ticket=ticket,
            expires_at=expires_at,
        )

    def open_download_with_ticket(
        self, *, organization_id: uuid.UUID, artifact_id: uuid.UUID, ticket: str
    ) -> tuple[Artifact, StoredObject]:
        """Validate a download ticket and return metadata and an open content stream.

        Recheck the ticket user's membership. Raise UnauthorizedError for an
        invalid, expired, mismatched ticket or inactive membership, NotFoundError
        for missing metadata/content, and AppError (503) for other storage-open
        failures. Database and later stream-read errors propagate.
        """
        invalid = UnauthorizedError("invalid_download_link", "The download link is invalid or has expired.")
        try:
            claims = jwt.decode(ticket, self.settings.jwt_secret_key, algorithms=[self.settings.jwt_algorithm])
            user_id = uuid.UUID(str(claims["uid"]))
        except (jwt.PyJWTError, KeyError, ValueError) as exc:
            raise invalid from exc
        if (
            claims.get("typ") != DOWNLOAD_TICKET_TYPE
            or claims.get("oid") != str(organization_id)
            or claims.get("aid") != str(artifact_id)
        ):
            raise invalid
        # Re-check membership so a removed or disabled member cannot use a link issued earlier.
        found = self.organizations.get_for_user(organization_id=organization_id, user_id=user_id)
        if found is None or found[1].status != MembershipStatus.ACTIVE.value:
            raise invalid
        artifact = self._require_artifact(organization_id, artifact_id)
        return artifact, self._open(artifact)

    def _open(self, artifact: Artifact) -> StoredObject:
        """Open content, mapping missing objects to NotFoundError and other failures to AppError (503).

        Raise ConflictError for an image artifact, which has no file. Errors raised later
        by the chunk iterator are not converted.
        """
        storage_key = _require_file(artifact)
        try:
            return self.storage.get(storage_key)
        except StoredObjectNotFoundError as exc:
            raise NotFoundError(
                "artifact_content_missing",
                "The artifact content is missing from storage.",
            ) from exc
        except Exception as exc:
            logger.exception("Artifact download from object storage failed")
            raise AppError(
                "storage_unavailable",
                "The artifact could not be read. Please try again later.",
                status_code=503,
            ) from exc
