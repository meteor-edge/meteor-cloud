"""Show in MeteorHub: a platform admin offers an artifact version to every organization.

Ticking the box writes the app folder the install code reads (from_artifact.py) and checks it like
the shipped catalog. An app of another organization is copied into the hub's own one, with its
images, so the original stays private. Only a ticked version is offered: a newer artifact version
reaches the hub when somebody ticks it too.
"""

from __future__ import annotations

import hashlib
import re
import tempfile
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.artifacts.app_page import read_page
from app.artifacts.image_check import ImageFacts, check_images, no_linux_build, platform_architectures
from app.artifacts.image_digest import DigestResolutionError, resolve_image_digest
from app.artifacts.kinds import ArtifactKind
from app.artifacts.models import HUB_SLUG, Artifact
from app.artifacts.service import ArtifactService
from app.audit.service import AuditRecorder
from app.authorization.platform import is_platform_admin, is_virtual
from app.authorization.service import AuthzService
from app.core.config import Settings
from app.core.exceptions import AppError, ConflictError, ForbiddenError, NotFoundError, ValidationAppError
from app.hub.archive import MAX_ARCHIVE_BYTES, check_files, pack
from app.hub.catalog import ARCHITECTURES, CatalogError, HubApp, catalog
from app.hub.from_artifact import (
    Listing,
    NotReadyError,
    app_files,
    artifact_parts,
    hub_version,
    listing_of,
    missing_parts,
    slug_of,
    special_parts,
)
from app.hub.home import HOME_NAME, artifact_spec, hub_home, is_built_in, lock_hub, save_artifact
from app.hub.models import HubPublishedApp
from app.hub.published import Entry, HubCatalog, check_upload, version_key
from app.identity.models import User
from app.ports.registry import RegistryUnavailableError
from app.ports.storage import ObjectStorage
from app.registry.catalog import registry_client
from app.registry.images import RegistryImages
from app.registry.models import HUB_NAMESPACE, RegistryNamespace
from app.registry.service import hub_namespace_free
from app.tenancy.models import Organization

# As the hub names CPUs, by what images call them.
_CPUS = {"amd64": "amd64", "arm64": "arm64", "arm/v7": "armv7", "arm/v6": "armv7"}


class HubListingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    category: str = Field(max_length=31)
    license: str = Field(max_length=64)
    license_text: str = Field(default="", max_length=200_000)
    homepage: str = Field(default="", max_length=300)
    # The app's web page asks for a login itself.
    web_login: bool = False


class HubListingResponse(HubListingRequest):
    """An artifact version and MeteorHub."""

    # MeteorHub offers this version now.
    shown: bool
    # The version of this app MeteorHub offers now; null when it offers none.
    offered_version: str | None = None
    offered_artifact_id: uuid.UUID | None = None
    # Comes with MeteorCloud and other apps need it: always there.
    helper: bool = False
    # As it comes with MeteorCloud: only a new version of it can be changed.
    built_in: bool = False
    # What is missing before it can be shown.
    problems: list[str] = Field(default_factory=list)
    # Parts of the app that its form cannot show or change.
    special_parts: list[str] = Field(default_factory=list)
    # Ticking copies the app into the hub's organization.
    copies: bool = False
    has_web: bool = False
    categories: list[str] = Field(default_factory=list)


@dataclass
class _Copy:
    source: str
    digest: str
    target: str
    tag: str


@dataclass
class _Images:
    """What the app's images are called in the hub, and what has to be copied for that."""

    names: dict[tuple[str, str | None], tuple[str, str | None]] = field(default_factory=dict)
    copies: list[_Copy] = field(default_factory=list)
    architectures: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)


class HubPublishing:
    def __init__(self, session: Session, storage: ObjectStorage, settings: Settings) -> None:
        self.session = session
        self.storage = storage
        self.settings = settings
        self.audit = AuditRecorder(session)
        self.authz = AuthzService(session)
        # Ask public registries; replaced in tests.
        self.look_up_images = check_images
        self.resolve_digest = resolve_image_digest
        self.registry: Any = None

    # ------------------------------------------------------------------ requests
    def show(self, actor: User, artifact_id: uuid.UUID) -> HubListingResponse:
        artifact = self._artifact(actor, artifact_id)
        return self._response(artifact)

    def publish(self, actor: User, artifact_id: uuid.UUID, payload: HubListingRequest) -> HubListingResponse:
        artifact = self._artifact(actor, artifact_id, lock=True)
        home = self._home()
        slug = self._slug(artifact, home)
        entry = HubCatalog(self.session).entries.get(slug)
        if entry is not None and entry.app.hidden:
            raise ValidationAppError("hub_app_helper", f"{entry.app.title} is always in MeteorHub: other apps need it.")
        row = self.session.scalar(select(HubPublishedApp).where(HubPublishedApp.slug == slug).with_for_update())
        before = row.version if row is not None and row.listed else None
        if row is None:
            row = HubPublishedApp(slug=slug)
        shipped = catalog().get(slug)
        if shipped is not None and is_built_in(artifact, slug):
            # As it comes with MeteorCloud: read from the catalog, also when a version of ours was in use.
            row.version, row.title = shipped.version, shipped.title
            row.archive = row.checksum_sha256 = None
            row.artifact_id, row.source_artifact_id = artifact.id, None
        else:
            self._write(actor, artifact, home, slug, row, entry, Listing(**payload.model_dump()))
        row.listed = True
        row.published_by_user_id = actor.id
        self.session.add(row)
        self.session.flush()
        self._record(actor, artifact, row, "hub_app.publish", previous_version=before)
        self.session.commit()
        return self._response(artifact)

    def unpublish(self, actor: User, artifact_id: uuid.UUID) -> HubListingResponse:
        """Take the app out, from any of its versions. Devices that have it keep it, with its settings and rollback."""
        artifact = self._artifact(actor, artifact_id)
        # Waits for installs that hold the row (HubService._hold_published).
        row = self.session.scalar(
            select(HubPublishedApp).where(HubPublishedApp.slug == self._slug(artifact, self._home())).with_for_update()
        )
        if row is None:
            raise NotFoundError("hub_app_not_found", "MeteorHub does not show this app.")
        shipped = catalog().get(row.slug)
        if shipped is not None and shipped.hidden:
            raise ValidationAppError("hub_app_helper", f"{shipped.title} is always in MeteorHub: other apps need it.")
        if row.listed:
            row.listed = False
            self._record(actor, artifact, row, "hub_app.unlist")
            self.session.commit()
        return self._response(artifact)

    # ------------------------------------------------------------------ helpers
    def _artifact(self, actor: User, artifact_id: uuid.UUID, *, lock: bool = False) -> Artifact:
        """An artifact version of an organization the platform admin belongs to, or of the hub's own.

        ``lock``: nobody deletes it, or changes what the hub offers, until the commit.
        """
        if not is_platform_admin(self.session, actor.id):
            raise ForbiddenError("platform_admin_required", "Only platform admins decide what MeteorHub shows.")
        if lock:
            lock_hub(self.session)
        artifact = self.session.get(
            Artifact,
            artifact_id,
            populate_existing=lock,
            with_for_update={"read": True, "key_share": True} if lock else None,
        )
        if artifact is None or artifact.hub_app is not None:
            raise NotFoundError("artifact_not_found", "Artifact was not found.")
        membership = self.authz.require_membership(user_id=actor.id, organization_id=artifact.organization_id)
        organization = self.session.get(Organization, artifact.organization_id)
        if is_virtual(membership) and not (organization is not None and organization.is_hub_home):
            raise ForbiddenError(
                "hub_not_a_member",
                "You are not a member of this organization, so its apps cannot be made public from here.",
            )
        return artifact

    def _home(self) -> Organization:
        home = hub_home(self.session)
        if home is None:
            raise AppError(
                "hub_not_ready",
                f"MeteorCloud is still making the organization {HOME_NAME} for MeteorHub. Try again in a minute.",
                status_code=503,
            )
        return home

    def _slug(self, artifact: Artifact, home: Organization) -> str:
        """The hub app this artifact is a version of; ConflictError when another app has its name."""
        at_home = artifact.organization_id == home.id
        known = (artifact.metadata_ or {}).get(HUB_SLUG) if at_home else None
        if known:
            return known
        slug = slug_of(artifact.name)
        row = self.session.scalar(select(HubPublishedApp).where(HubPublishedApp.slug == slug))
        if row is not None:
            source = home.id if row.source_organization_id is None else row.source_organization_id
            ours = slug not in catalog() and row.title.lower() == artifact.name.lower()
            taken = not ours or source != artifact.organization_id
        else:
            taken = slug in catalog() or (not at_home and self._at_home(home, artifact.name) is not None)
        if taken:
            raise ConflictError(
                "hub_app_exists", f"There is another app named {artifact.name} already. Give yours another name."
            )
        return slug

    def _at_home(self, home: Organization, name: str, version: str | None = None) -> Artifact | None:
        query = select(Artifact).where(
            Artifact.organization_id == home.id,
            Artifact.kind.in_((ArtifactKind.DOCKER, ArtifactKind.DOCKER_COMPOSE)),
            func.lower(Artifact.name) == name.lower(),
            Artifact.hub_app.is_(None),
        )
        if version is not None:
            query = query.where(func.lower(Artifact.version) == version.lower())
        return self.session.scalar(query.limit(1))

    def _write(
        self,
        actor: User,
        artifact: Artifact,
        home: Organization,
        slug: str,
        row: HubPublishedApp,
        entry: Entry | None,
        listing: Listing,
    ) -> None:
        """The artifact as the app the hub offers from now on, checked. The caller commits."""
        base = entry.app if entry is not None else None
        again = artifact.id in (row.artifact_id, row.source_artifact_id)
        page = read_page(artifact)
        images = self._images(artifact, slug, base, again)
        artifacts = ArtifactService(self.session, self.storage, settings=self.settings)
        try:
            files = artifacts._read_stack_bundle(artifact) if artifact.kind == ArtifactKind.DOCKER_COMPOSE else {}
            written = app_files(
                artifact,
                page,
                files,
                listing,
                slug=slug,
                base=base,
                architectures=images.architectures,
                device_types=self._device_types(artifact, images.problems),
                image=lambda name, digest: images.names.get((name, digest), (name, digest)),
            )
            if images.problems:
                raise NotReadyError(images.problems)
            written = check_files(written)
            others = {
                other: item.app for other, item in HubCatalog(self.session).entries.items() if item.published
            }
            with tempfile.TemporaryDirectory() as scratch:
                app = check_upload(written, others, Path(scratch), None if again else base)
                data = pack(written)
                if len(data) > MAX_ARCHIVE_BYTES:
                    raise CatalogError(f"the app's files are over {MAX_ARCHIVE_BYTES // (1024 * 1024)} MB packed")
                self._copy_images(images.copies)
                row.from_upload = False
                if artifact.organization_id == home.id:
                    row.artifact_id, row.source_artifact_id = artifact.id, None
                else:
                    self._copy_home(actor, artifact, home, row, app, Path(scratch) / slug, again)
        except (NotReadyError, CatalogError) as exc:
            problems = [*exc.problems, *images.problems] if isinstance(exc, NotReadyError) else [str(exc)]
            raise ValidationAppError("hub_app_invalid", " ".join(dict.fromkeys(problems))) from exc
        row.version, row.title = app.version, app.title
        row.archive, row.checksum_sha256 = data, hashlib.sha256(data).hexdigest()

    def _copy_home(
        self,
        actor: User,
        artifact: Artifact,
        home: Organization,
        row: HubPublishedApp,
        app: HubApp,
        folder: Path,
        again: bool,
    ) -> None:
        copy = self.session.get(Artifact, row.artifact_id) if again and row.artifact_id else None
        if copy is not None:
            parts = artifact_parts(app, folder)
            if artifact_spec(self.settings, parts) != copy.spec:
                # A version's content never changes: devices may run it.
                raise ConflictError(
                    "hub_app_changed",
                    f"The settings of {artifact.name} {artifact.version} changed what devices run since MeteorHub "
                    "shows it. Make a new version and show that one.",
                )
            copy.app_page = parts.page.stored()
            return
        if self._at_home(home, artifact.name, artifact.version) is not None:
            raise ConflictError(
                "artifact_exists",
                f"{home.name} has {artifact.name} {artifact.version} already. Make a new version of yours.",
            )
        try:
            copy = save_artifact(
                self.session,
                self.storage,
                self.settings,
                organization_id=home.id,
                app=app,
                folder=folder,
                version=artifact.version,
                created_by=actor.id,
            )
        except OSError as exc:
            raise AppError(
                "storage_unavailable", "The app could not be stored. Please try again later.", status_code=503
            ) from exc
        row.artifact_id, row.source_artifact_id = copy.id, artifact.id
        row.source_organization_id = artifact.organization_id

    def _device_types(self, artifact: Artifact, problems: list[str]) -> list[str]:
        """Every organization has its own device types; the built-in ones mean the same everywhere."""
        keys = []
        for device_type in artifact.device_types:
            key = (device_type.metadata_ or {}).get("builtin")
            if key:
                keys.append(key)
            else:
                problems.append(
                    f"It is made for {device_type.name}, a device type only this organization has. "
                    "Choose built-in device types, or none."
                )
        return sorted(keys)

    # ------------------------------------------------------------------ images
    def _images(self, artifact: Artifact, slug: str, base: HubApp | None, again: bool) -> _Images:
        """Where devices of every organization get the app's images, and the CPUs they are built for.

        ``again``: the hub has this version already, and it keeps the exact images it has.
        """
        out = _Images()
        spec = artifact.spec or {}
        if artifact.kind == ArtifactKind.DOCKER:
            name = (artifact.image_ref or spec.get("image") or "").split("@", 1)[0]
            used = [(name, artifact.image_digest or spec.get("image_digest"))] if name else []
        else:
            used = [(s["image"], s.get("image_digest")) for s in spec.get("services") or []]
        # What the version in the hub uses already was checked with it.
        known = {(s.image, s.image_digest) for s in base.stack.services} if base is not None else set()
        own = {s.image for s in base.stack.services if s.platform_image} if base is not None else set()
        pinned = {s.image: s.image_digest for s in base.stack.services} if base is not None and again else {}
        host = f"{self.settings.registry_public_host}/"
        cpus: list[set[str]] = []
        public: list[tuple[str, str]] = []
        for name, digest in dict.fromkeys(used):
            if name.removesuffix(":latest") in own:
                cpus.append(set(base.architectures) if base else set())
            elif self.settings.registry_public_host and name.startswith(host):
                cpus.append(self._own_image(artifact, slug, name, digest, out))
            elif (name, digest or pinned.get(name)) in known:
                out.names[(name, digest)] = (name, digest or pinned.get(name))
                cpus.append(set(base.architectures) if base else set())
            else:
                try:
                    digest_now = digest or self.resolve_digest(name)
                except DigestResolutionError as exc:
                    out.problems.append(f"{name} cannot be pinned to its exact version: {exc}")
                    continue
                out.names[(name, digest)] = (name, digest_now)
                public.append((name, digest_now))
        if self.settings.release_resolve_image_digests and public:
            found = self.look_up_images([f"{name}@{digest}" for name, digest in public])
            for name, digest in public:
                facts = found.get(f"{name}@{digest}") or ImageFacts("unknown", "The registry was not asked.")
                if facts.status != "ok":
                    out.problems.append(f"{name} cannot be downloaded by every device. {facts.message or ''}".strip())
                cpus.append(self._cpus(facts.architectures))
        # Nothing known about an image says nothing against a CPU.
        fits = [name for name in ARCHITECTURES if all(not built or name in built for built in cpus)]
        if cpus and not fits:
            out.problems.append("Its images are not built for a common CPU (amd64, arm64 or armv7).")
        out.architectures = fits or list(ARCHITECTURES)
        return out

    @staticmethod
    def _cpus(architectures: list[str]) -> set[str]:
        return {_CPUS.get(name, name) for name in architectures}

    def _own_image(self, artifact: Artifact, slug: str, name: str, digest: str | None, out: _Images) -> set[str]:
        """An image of this installation's registry: other organizations can pull it from ``hub/`` only."""
        images = RegistryImages(self.session, self.settings, self.registry)
        repository, _, tag = name.removeprefix(f"{self.settings.registry_public_host}/").rpartition(":")
        namespace, _, path = repository.partition("/")
        owner = self.session.get(RegistryNamespace, namespace)
        if digest is None:
            out.problems.append(f"{name} is not pinned to its exact version. Save a new version of the app.")
            return set()
        platforms = images._platforms(artifact.organization_id, name, digest)
        if problem := no_linux_build(name, platforms):
            out.problems.append(problem)
        cpus = self._cpus(platform_architectures(platforms))
        if namespace == HUB_NAMESPACE and owner is None:
            return cpus
        if owner is None or owner.organization_id != artifact.organization_id:
            out.problems.append(f"{name} belongs to another organization.")
            return set()
        if not hub_namespace_free(self.session):
            out.problems.append(f"An organization has the registry name {HUB_NAMESPACE}/, which MeteorHub needs.")
            return set()
        # The digest in the tag: a tag pushed again never changes what the hub has.
        target = f"{HUB_NAMESPACE}/{slug}/{path}"
        copied = f"{re.sub(r'-[0-9a-f]{12}$', '', tag)[:100]}-{digest.removeprefix('sha256:')[:12]}"
        out.copies.append(_Copy(repository, digest, target, copied))
        out.names[(name, digest)] = (f"{self.settings.registry_public_host}/{target}:{copied}", digest)
        return cpus

    def _copy_images(self, copies: list[_Copy]) -> None:
        if not copies:
            return
        registry = self.registry or registry_client(self.session, self.settings)
        if registry is None:
            raise ValidationAppError("registry_disabled", "The container registry is not enabled on this platform.")
        try:
            for copy in copies:
                registry.copy(copy.source, copy.digest, copy.target, copy.tag)
        except RegistryUnavailableError as exc:
            raise AppError("registry_unavailable", str(exc), status_code=503) from exc

    # ------------------------------------------------------------------ answers
    def _response(self, artifact: Artifact) -> HubListingResponse:
        page = read_page(artifact)
        hub = HubCatalog(self.session)
        categories = sorted({"tools", *(name for entry in hub.entries.values() for name in entry.app.categories)})
        problems = missing_parts(artifact, page)
        try:
            home = self._home()
            slug = self._slug(artifact, home)
        except AppError as exc:
            return HubListingResponse(
                **asdict(Listing()),
                shown=False,
                problems=[exc.message, *problems],
                categories=categories,
                has_web=page.web is not None,
            )
        row = self.session.scalar(select(HubPublishedApp).where(HubPublishedApp.slug == slug))
        entry = hub.entries.get(slug)
        listing = listing_of(entry.app, entry.folder) if entry is not None else Listing()
        helper = entry is not None and entry.app.hidden
        offered = row is not None and entry is not None and entry.listed
        same = row is not None and artifact.id in (row.artifact_id, row.source_artifact_id)
        if entry is not None and row is not None and not same:
            version = hub_version(artifact.version)
            newer = version is None or version_key(version) > version_key(entry.app.version)
            if not newer and not is_built_in(artifact, slug):
                problems.append(f"MeteorHub has {entry.app.version}. Only a newer version can replace it.")
        return HubListingResponse(
            **asdict(listing),
            shown=bool(offered and same),
            offered_version=entry.app.version if offered and entry is not None else None,
            offered_artifact_id=row.artifact_id if offered and row is not None else None,
            helper=helper,
            built_in=is_built_in(artifact, slug),
            problems=[] if helper else problems,
            special_parts=special_parts(entry.app) if entry is not None else [],
            copies=artifact.organization_id != home.id,
            has_web=page.web is not None,
            categories=categories,
        )

    def _record(self, actor: User, artifact: Artifact, row: HubPublishedApp, action: str, **more: Any) -> None:
        self.audit.record(
            actor=actor,
            organization_id=artifact.organization_id,
            action=action,
            resource_type="hub_app",
            resource_id=row.id,
            metadata={"slug": row.slug, "version": row.version, "artifact_id": str(artifact.id), **more},
        )
