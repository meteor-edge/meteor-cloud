"""Platform admins publish, unlist and remove MeteorHub apps of their own (app/hub/published.py)."""

from __future__ import annotations

import hashlib
import re
import tempfile
import tomllib
from base64 import b64decode, b64encode
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.artifacts.image_digest import DigestResolutionError, resolve_image_digest
from app.artifacts.models import Artifact
from app.audit.service import AuditRecorder
from app.authorization.platform import is_platform_admin
from app.core.config import get_settings
from app.core.exceptions import ConflictError, ForbiddenError, NotFoundError, ValidationAppError
from app.deployments.models import Deployment
from app.deployments.software_models import DeviceSoftware, SoftwareSyncStatus
from app.hub.archive import MAX_ARCHIVE_BYTES, MAX_FILES, check_files, pack, pack_zip, read_archive, read_folder
from app.hub.catalog import CatalogError, HubApp, catalog, local_bus_users
from app.hub.drafts import HubAppDraft, draft_files
from app.hub.models import HubLocalLogin, HubPublishedApp
from app.hub.published import Entry, HubCatalog, check_upload, manifest_of, version_key
from app.identity.models import User
from app.ports.registry import RegistryUnavailableError
from app.registry.catalog import hub_image_digest
from app.registry.models import HUB_NAMESPACE


class PublishedAppResponse(BaseModel):
    slug: str
    title: str
    version: str
    listed: bool
    # A newer version of an app that comes with MeteorCloud: Remove goes back to that one.
    builtin: bool
    size_bytes: int
    checksum_sha256: str
    # Devices of every organization that should run the app now.
    installed_on: int
    updated_at: datetime


class PublishedAppUpdate(BaseModel):
    listed: bool


class AppFile(BaseModel):
    """One file of an app: ``text``, or ``base64`` when it is not UTF-8."""

    path: str = Field(min_length=1)  # check_files has the limits, also for uploaded archives
    text: str | None = None
    base64: str | None = None

    @classmethod
    def of(cls, path: str, data: bytes) -> AppFile:
        try:
            return cls(path=path, text=data.decode("utf-8"))
        except UnicodeDecodeError:
            return cls(path=path, base64=b64encode(data).decode())

    def data(self) -> bytes:
        if self.text is not None:
            return self.text.encode("utf-8")
        try:
            return b64decode(self.base64 or "", validate=True)
        except ValueError as exc:
            raise ValidationAppError("hub_app_invalid", f"{self.path}: not valid base64.") from exc


class AppSource(BaseModel):
    slug: str
    version: str
    builtin: bool
    files: list[AppFile]


class AppFiles(BaseModel):
    files: list[AppFile] = Field(min_length=1, max_length=MAX_FILES)


def pin_images(text: str, manifest: dict[str, Any], previous: HubApp | None, lookup: Callable[[str], str]) -> str:
    """app.toml with the digest of every image that has none, or whose image changed while its
    digest did not. Devices pull by digest, so one of another image is refused."""
    stack = manifest.get("stack")
    services = stack.get("services") if isinstance(stack, dict) else None
    if not isinstance(services, list) or not all(isinstance(service, dict) for service in services):
        return text  # the full check says what is wrong
    before = {(s.image, s.image_digest) for s in previous.stack.services} if previous is not None else set()
    old_digests = {digest for _, digest in before}
    blocks = re.split(r"(?m)^(?=[ \t]*\[\[[ \t]*stack\.services[ \t]*\]\])", text)
    looked_up: dict[int, str] = {}
    for number, service in enumerate(services, start=1):
        image, digest = service.get("image"), service.get("image_digest")
        if not isinstance(image, str) or not isinstance(digest, str | None) or service.get("platform_image"):
            continue
        if digest and (image, digest) in before:
            continue
        try:
            found = lookup(image)
        except DigestResolutionError as exc:
            if digest and digest not in old_digests:
                continue  # a registry only the devices can read: the author's digest is all there is
            raise CatalogError(f"could not look up the image {image}: {exc} Add its image_digest to app.toml.") from exc
        if digest == found:
            continue
        if digest and digest not in old_digests:
            raise CatalogError(
                f"image_digest is not the one of {image}, which is {found}. "
                "Delete the image_digest line to have it looked up."
            )
        looked_up[number] = found
        if len(blocks) != len(services) + 1:
            continue  # written another way: refused below
        line = f'image_digest = "{found}"'
        block = re.sub(r"(?m)^[ \t]*image_digest[ \t]*=.*\n?", "", blocks[number], count=1)
        blocks[number] = re.sub(r"(?m)^([ \t]*image[ \t]*=.*)$", rf"\g<1>\n{line}", block, count=1)
    text = "".join(blocks)
    try:
        pinned = tomllib.loads(text)["stack"]["services"]
    except tomllib.TOMLDecodeError:
        pinned = services  # the image is written over several lines
    for number, found in looked_up.items():
        service = pinned[number - 1]
        if service.get("image_digest") != found:
            raise CatalogError(f'write image_digest = "{found}" for the image {service["image"]} in app.toml.')
    return text


class HubPublishing:
    def __init__(self, session: Session) -> None:
        self.session = session
        self.audit = AuditRecorder(session)

    def _require(self, actor: User) -> None:
        if not is_platform_admin(self.session, actor.id):
            raise ForbiddenError("platform_admin_required", "Only platform admins publish MeteorHub apps.")

    def list_apps(self, actor: User) -> list[PublishedAppResponse]:
        self._require(actor)
        rows = self.session.scalars(select(HubPublishedApp).order_by(HubPublishedApp.slug)).all()
        return [self._response(row) for row in rows]

    def source(self, actor: User, slug: str) -> AppSource:
        """The files of the version users install now, shipped or published."""
        self._require(actor)
        entry = self._entry(slug)
        files = [AppFile.of(name, data) for name, data in read_folder(entry.folder).items()]
        return AppSource(slug=slug, version=entry.app.version, builtin=not entry.published, files=files)

    def archive(self, actor: User, slug: str) -> bytes:
        self._require(actor)
        return pack_zip(slug, read_folder(self._entry(slug).folder))

    def draft(self, actor: User, draft: HubAppDraft) -> AppSource:
        """The files of a new app from the short form; nothing is stored."""
        self._require(actor)
        try:
            files = draft_files(draft)
            manifest = manifest_of(files)
        except CatalogError as exc:
            raise ValidationAppError("hub_app_invalid", str(exc)) from exc
        if manifest["slug"] in HubCatalog(self.session).entries:
            raise ConflictError("hub_app_exists", f"There is an app {manifest['slug']} already. Pick another name.")
        listed = [AppFile.of(name, data) for name, data in files.items()]
        return AppSource(slug=manifest["slug"], version=manifest["version"], builtin=False, files=listed)

    def publish_archive(self, actor: User, data: bytes) -> PublishedAppResponse:
        self._require(actor)
        try:
            files = read_archive(data)
        except CatalogError as exc:
            raise ValidationAppError("hub_app_invalid", str(exc)) from exc
        return self.publish(actor, files)

    def publish(self, actor: User, files: dict[str, bytes]) -> PublishedAppResponse:
        """Add an app, or a new version of one (shipped ones too): checked like the shipped catalog."""
        self._require(actor)
        # One publish at a time, so versions and broker logins are checked against what is there on commit.
        self.session.execute(select(func.pg_advisory_xact_lock(func.hashtextextended("hub-publish", 0))))
        entries = HubCatalog(self.session).entries
        others = {slug: entry.app for slug, entry in entries.items() if entry.published}
        with tempfile.TemporaryDirectory() as scratch:
            try:
                files = check_files(files)
                manifest = manifest_of(files)
                entry = entries.get(manifest["slug"])
                previous = entry.app if entry is not None else None
                if previous is not None and previous.version == manifest.get("version"):
                    raise ConflictError(
                        "hub_app_version_exists",
                        f"{previous.title} {previous.version} exists already. Raise the version.",
                    )
                text = pin_images(files["app.toml"].decode("utf-8"), manifest, previous, self._digest)
                files["app.toml"] = text.encode("utf-8")
                app = check_upload(files, others, Path(scratch), previous)
                data = pack(files)
                if len(data) > MAX_ARCHIVE_BYTES:
                    raise CatalogError(f"the app is over {MAX_ARCHIVE_BYTES // (1024 * 1024)} MB packed")
            except CatalogError as exc:
                raise ValidationAppError("hub_app_invalid", str(exc)) from exc
        row = self.session.scalar(select(HubPublishedApp).where(HubPublishedApp.slug == app.slug).with_for_update())
        if row is not None and version_key(row.version) >= version_key(app.version):  # published meanwhile
            raise ConflictError(
                "hub_app_version_exists", f"{app.slug} {row.version} is published already. Raise the version."
            )
        previous = row.version if row is not None else None
        if row is None:
            row = HubPublishedApp(slug=app.slug, listed=True)
            self.session.add(row)
        elif entry is not None and not entry.published:
            row.listed = True  # the shipped version was in use again: it stays in the hub
        row.version, row.title = app.version, app.title
        row.archive, row.size_bytes = data, len(data)
        row.checksum_sha256 = hashlib.sha256(data).hexdigest()
        row.published_by_user_id = actor.id
        self.session.flush()
        self.audit.record(
            actor=actor,
            action="hub_app.publish",
            resource_type="hub_app",
            resource_id=row.id,
            metadata={"slug": app.slug, "version": app.version, "previous_version": previous},
        )
        self.session.commit()
        return self._response(row)

    def update(self, actor: User, slug: str, payload: PublishedAppUpdate) -> PublishedAppResponse:
        self._require(actor)
        row = self._row(slug)
        if row.listed != payload.listed:
            row.listed = payload.listed
            self.audit.record(
                actor=actor,
                action="hub_app.list" if payload.listed else "hub_app.unlist",
                resource_type="hub_app",
                resource_id=row.id,
                metadata={"slug": slug, "version": row.version},
            )
            self.session.commit()
        return self._response(row)

    def remove(self, actor: User, slug: str, version: str | None = None) -> None:
        """Only when no device of any organization should run it; unlist it first otherwise.
        ``version`` is the one the admin saw: a newer one published since is not removed."""
        self._require(actor)
        # Waits for installs that hold the row (HubService._hold_published), then counts them too.
        row = self._row(slug, for_update=True)
        if version is not None and version != row.version:
            raise ConflictError(
                "hub_app_changed", f"{row.title} {row.version} was published in the meantime. Look at it again first."
            )
        installed = self._installed_on(slug)
        # A shipped app goes back to the version MeteorCloud has, so devices keep an app they can manage.
        if installed and slug not in catalog():
            raise ConflictError(
                "hub_app_in_use",
                f"{slug} is installed on {installed} device(s). Unlist it so no one installs it again, "
                "and remove it once they uninstalled it.",
            )
        self.audit.record(
            actor=actor,
            action="hub_app.remove",
            resource_type="hub_app",
            resource_id=row.id,
            metadata={"slug": slug, "version": row.version},
        )
        apps = HubCatalog(self.session).apps
        login = apps.pop(slug).local_bus if slug in apps and slug not in catalog() else None
        if login is not None and login.user not in local_bus_users(apps):
            # Another app may take the login's name later: it gets a password of its own.
            self.session.execute(delete(HubLocalLogin).where(HubLocalLogin.username == login.user))
        self.session.delete(row)
        self.session.commit()

    def _digest(self, image: str) -> str:
        """The image's digest, from its registry; MeteorHub's own namespace is asked directly."""
        settings = get_settings()
        prefix = f"{settings.registry_public_host}/{HUB_NAMESPACE}/"
        if settings.registry_provider == "none" or not image.startswith(prefix):
            return resolve_image_digest(image)
        repository, _, tag = image.removeprefix(prefix).partition(":")
        try:
            digest = hub_image_digest(self.session, settings, repository, tag or "latest")
        except RegistryUnavailableError as exc:
            raise DigestResolutionError(str(exc)) from exc
        if digest is None:
            raise DigestResolutionError("it is not in this installation's registry.")
        return digest

    def _entry(self, slug: str) -> Entry:
        entry = HubCatalog(self.session).entries.get(slug)
        if entry is None:
            raise NotFoundError("hub_app_not_found", f"No MeteorHub app {slug}.")
        return entry

    def _row(self, slug: str, *, for_update: bool = False) -> HubPublishedApp:
        statement = select(HubPublishedApp).where(HubPublishedApp.slug == slug)
        row = self.session.scalar(statement.with_for_update() if for_update else statement)
        if row is None:
            hint = " It comes with MeteorCloud and has no version published here." if slug in catalog() else ""
            raise NotFoundError("hub_app_not_found", f"No published MeteorHub app {slug}.{hint}")
        return row

    def _installed_on(self, slug: str) -> int:
        return int(
            self.session.scalar(
                select(func.count(func.distinct(DeviceSoftware.device_id)))
                .join(Deployment, Deployment.id == DeviceSoftware.desired_deployment_id)
                .join(Artifact, Artifact.id == Deployment.artifact_id)
                .where(Artifact.hub_app == slug, DeviceSoftware.sync_status != SoftwareSyncStatus.CANCELLED.value)
            )
            or 0
        )

    def _response(self, row: HubPublishedApp) -> PublishedAppResponse:
        return PublishedAppResponse(
            slug=row.slug,
            title=row.title,
            version=row.version,
            listed=row.listed,
            builtin=row.slug in catalog(),
            size_bytes=row.size_bytes,
            checksum_sha256=row.checksum_sha256,
            installed_on=self._installed_on(row.slug),
            updated_at=row.updated_at,
        )
