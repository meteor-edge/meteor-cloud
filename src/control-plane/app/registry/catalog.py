"""The image list: a copy of the registry's tags, kept by its notifications and a periodic comparison."""

from __future__ import annotations

import asyncio
import logging
import re
import time
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, func, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.adapters import container_registry
from app.artifacts.models import Artifact
from app.artifacts.registry_images import registry_artifact_digests, sync_registry_artifact
from app.audit.service import AuditRecorder
from app.authorization.service import AuthzService
from app.core.config import Settings, get_settings
from app.core.exceptions import AppError, NotFoundError
from app.deployments.models import Deployment
from app.devices.schemas import Page
from app.identity.models import User
from app.ports.registry import ContainerRegistry, RegistryUnavailableError
from app.registry.access import sign_access_token
from app.registry.models import HUB_NAMESPACE, ContainerImage, RegistryNamespace, RegistryToken
from app.registry.schemas import ImageRepositoryResponse, ImageTagResponse

logger = logging.getLogger(__name__)

# Fixed pg advisory lock key for the reconciliation ("images" in ASCII).
RECONCILE_LOCK_KEY = 0x696D61676573
_DIGEST_RE = re.compile(r"sha256:[a-f0-9]{64}")
_TAG_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]{0,127}")

# Tags that keep the images of deploys and artifacts (RegistryImages); not listed.
PIN_PREFIX = "meteorcloud-pin-"


def pin_tag(digest: str) -> str:
    return PIN_PREFIX + digest.removeprefix("sha256:")


# Who we are in the access tokens we sign for ourselves, and so in the events of what we do.
_OWN_SUBJECT = "meteorcloud"


def registry_client(session: Session, settings: Settings) -> ContainerRegistry | None:
    return container_registry(
        settings,
        lambda access: sign_access_token(session, settings, subject=_OWN_SUBJECT, access=access),
    )


def hub_image_digest(session: Session, settings: Settings, repository: str, reference: str) -> str | None:
    """Digest of ``hub/<repository>:<reference>`` in this installation's registry; None when it is not there."""
    registry = registry_client(session, settings)
    if registry is None or session.get(RegistryNamespace, HUB_NAMESPACE) is not None:
        return None
    return registry.digest(f"{HUB_NAMESPACE}/{repository}", reference)


class CatalogService:
    def __init__(
        self, session: Session, settings: Settings | None = None, registry: ContainerRegistry | None = None
    ) -> None:
        self.session = session
        self.settings = settings or get_settings()
        self._registry = registry or registry_client(session, self.settings)
        self.authz = AuthzService(session)
        self.audit = AuditRecorder(session)

    @property
    def registry(self) -> ContainerRegistry:
        if self._registry is None:
            raise NotFoundError("registry_disabled", "The container registry is not enabled on this platform.")
        return self._registry

    # --- keeping the copy ---------------------------------------------------

    def handle_events(self, events: list[dict[str, Any]]) -> None:
        """Events only say where to look: everything stored is read back from the registry."""
        for event in events:
            target = event.get("target")
            if not isinstance(target, dict):
                continue
            repository, tag = str(target.get("repository") or ""), str(target.get("tag") or "")
            if self._is_hub(repository):
                self._audit_hub(event, repository, tag)
                continue
            owner = self._owner(repository)
            if owner is None:
                continue
            organization_id, path = owner
            if event.get("action") == "push" and not tag.startswith(PIN_PREFIX) and _TAG_RE.fullmatch(tag):
                actor = event.get("actor")
                pushed_by = self._pushed_by(organization_id, actor.get("name") if isinstance(actor, dict) else None)
                digest = target.get("digest")
                self._wait_for(repository, tag, digest)
                self.sync_tag(
                    organization_id,
                    repository,
                    path,
                    tag,
                    pushed_by=pushed_by,
                    pushed_digest=digest if isinstance(digest, str) else None,
                )
            elif event.get("action") == "delete":
                self._sync_repository(organization_id, repository, path)
            self.session.commit()

    def _audit_hub(self, event: dict[str, Any], repository: str, tag: str) -> None:
        """MeteorHub images belong to no organization: record who changed one in the audit log of
        the organization whose token did it (a platform admin's)."""
        action = event.get("action")
        actor = event.get("actor")
        subject = actor.get("name") if isinstance(actor, dict) else ""
        # Our own pin tags are no news. By who did it, not by the tag: anyone who pushes picks that.
        if action not in {"push", "delete"} or subject == _OWN_SUBJECT:
            return
        try:
            token = self.session.get(RegistryToken, uuid.UUID(str(subject)))
        except ValueError:
            token = None
        digest = (event.get("target") or {}).get("digest")
        self.audit.record(
            organization_id=token.organization_id if token is not None else None,
            action=f"hub_image.{action}",
            resource_type="image",
            resource_id=None,
            actor_type="registry_token" if token is not None else "system",
            actor_id=token.id if token is not None else "registry",
            metadata={
                "repository": repository[:256],
                "tag": tag[:128],
                "digest": digest if isinstance(digest, str) else None,
                "user_id": str(token.user_id) if token is not None and token.user_id else None,
                # A token deleted since then (with its organization) is only known by its id.
                **({"token": str(subject)[:64]} if token is None and subject else {}),
            },
        )
        self.session.commit()

    def _wait_for(self, repository: str, tag: str, digest: Any) -> None:
        """The registry announces a push before it writes the tag."""
        for _ in range(10):
            if not isinstance(digest, str) or self.registry.digest(repository, tag) == digest:
                return
            time.sleep(0.2)

    def _owner(self, repository: str) -> tuple[uuid.UUID, str] | None:
        namespace, _, path = repository.partition("/")
        row = self.session.get(RegistryNamespace, namespace) if path and len(path) <= 255 else None
        return (row.organization_id, path) if row is not None and row.organization_id is not None else None

    def _is_hub(self, repository: str) -> bool:
        """A MeteorHub image: the namespace of no organization (see ``hub_namespace_free``)."""
        return (
            repository.startswith(f"{HUB_NAMESPACE}/") and self.session.get(RegistryNamespace, HUB_NAMESPACE) is None
        )

    def _is_deleted(self, repository: str) -> bool:
        """In the namespace of an organization that was deleted; unknown namespaces are left alone."""
        row = self.session.get(RegistryNamespace, repository.partition("/")[0])
        return row is not None and row.organization_id is None

    def _pushed_by(self, organization_id: uuid.UUID, subject: Any) -> uuid.UUID | None:
        try:
            token = self.session.get(RegistryToken, uuid.UUID(str(subject)))
        except ValueError:
            return None
        return token.id if token is not None and token.organization_id == organization_id else None

    def sync_tag(
        self,
        organization_id: uuid.UUID,
        repository: str,
        path: str,
        tag: str,
        *,
        pushed_by: uuid.UUID | None = None,
        pushed_digest: str | None = None,
    ) -> None:
        # Until the commit: what was read here cannot overwrite what another worker reads later.
        lock = func.hashtextextended(f"registry-tag:{repository}:{tag}", 0)
        self.session.execute(select(func.pg_advisory_xact_lock(lock)))
        manifest = self.registry.manifest(repository, tag)
        key = {"organization_id": organization_id, "repository": path, "tag": tag}
        if manifest is None:
            self.session.execute(delete(ContainerImage).filter_by(**key))
            return
        previous = self.session.scalar(select(ContainerImage.digest).filter_by(**key))
        if manifest.digest != pushed_digest:
            # A comparison, or a late event: keep what the push's own event stored.
            if previous == manifest.digest:
                return
            if pushed_digest is not None:
                pushed_by = None  # the tag has moved on: not the push that was announced
        values = {
            "digest": manifest.digest,
            "media_type": manifest.media_type,
            "size_bytes": manifest.size_bytes,
            "platforms": [
                {"os": p.os, "architecture": p.architecture, "variant": p.variant, "size_bytes": p.size_bytes}
                for p in manifest.platforms
            ],
            "pushed_at": datetime.now(UTC),
            "pushed_by_token_id": pushed_by,
            # Made in this transaction, just below.
            "artifact_digest": manifest.digest,
        }
        statement = insert(ContainerImage).values(id=uuid.uuid4(), **key, **values)
        self.session.execute(
            statement.on_conflict_do_update(
                constraint="uq_container_images_repository_tag", set_={**values, "updated_at": func.now()}
            )
        )
        self._sync_artifact(
            organization_id,
            repository,
            path,
            tag,
            digest=manifest.digest,
            size_bytes=manifest.size_bytes,
            platforms=values["platforms"],
            pushed_by=pushed_by,
        )
        if previous is not None and previous != manifest.digest:
            # The tag moved: the old content stays while an artifact version uses it.
            self._pin_if_used(organization_id, repository, previous)

    def _sync_artifact(
        self,
        organization_id: uuid.UUID,
        repository: str,
        path: str,
        tag: str,
        *,
        digest: str,
        size_bytes: int,
        platforms: list[dict[str, Any]],
        pushed_by: uuid.UUID | None,
    ) -> None:
        token = self.session.get(RegistryToken, pushed_by) if pushed_by is not None else None
        sync_registry_artifact(
            self.session,
            organization_id=organization_id,
            repository=path,
            tag=tag,
            image_ref=f"{self.settings.registry_public_host}/{repository}:{tag}",
            digest=digest,
            size_bytes=size_bytes,
            platforms=platforms,
            created_by_user_id=token.user_id if token is not None else None,
            pushed_by_token_id=pushed_by,
        )

    def _artifact_digests(self, organization_id: uuid.UUID, repository: str) -> set[str]:
        return registry_artifact_digests(
            self.session, organization_id, f"{self.settings.registry_public_host}/{repository}:"
        )

    def _pin_if_used(self, organization_id: uuid.UUID, repository: str, digest: str) -> None:
        if digest in self._artifact_digests(organization_id, repository):
            self.registry.tag(repository, digest, pin_tag(digest))

    def _sync_missing_artifacts(self, organization_id: uuid.UUID, repository: str, path: str) -> None:
        """Artifacts for images stored before pushes made them, or whose artifact step was missed."""
        tags = self.session.scalars(
            select(ContainerImage.tag).where(
                ContainerImage.organization_id == organization_id,
                ContainerImage.repository == path,
                ContainerImage.artifact_digest.is_distinct_from(ContainerImage.digest),
            )
        ).all()
        for tag in tags:
            lock = func.hashtextextended(f"registry-tag:{repository}:{tag}", 0)
            self.session.execute(select(func.pg_advisory_xact_lock(lock)))
            image = self.session.scalar(
                select(ContainerImage).filter_by(organization_id=organization_id, repository=path, tag=tag)
            )
            # Only while the registry still has this tag at this digest (read under the lock):
            # a stale row is removed by the caller, a moved tag was handled by sync_tag.
            if (
                image is not None
                and image.artifact_digest != image.digest
                and self.registry.digest(repository, tag) == image.digest
            ):
                self._sync_artifact(
                    organization_id,
                    repository,
                    path,
                    tag,
                    digest=image.digest,
                    size_bytes=image.size_bytes,
                    platforms=image.platforms,
                    pushed_by=image.pushed_by_token_id,
                )
                image.artifact_digest = image.digest
            self.session.commit()  # one tag's lock at a time

    def _sync_repository(self, organization_id: uuid.UUID, repository: str, path: str) -> None:
        # Read before the registry: a tag pushed meanwhile is not in it, so it is not removed.
        known = {
            tag: (digest, pushed_at)
            for tag, digest, pushed_at in self.session.execute(
                select(ContainerImage.tag, ContainerImage.digest, ContainerImage.pushed_at).where(
                    ContainerImage.organization_id == organization_id, ContainerImage.repository == path
                )
            )
        }
        found = [tag for tag in self.registry.list_tags(repository) if _TAG_RE.fullmatch(tag)]
        tags = [tag for tag in found if not tag.startswith(PIN_PREFIX)]
        for tag in tags:
            stored = known.get(tag)
            if stored is None or stored[0] != self.registry.digest(repository, tag):
                self.sync_tag(organization_id, repository, path, tag)
                self.session.commit()  # one tag's lock at a time
        self._sync_missing_artifacts(organization_id, repository, path)
        for tag in known.keys() - set(tags):
            # Only the row that was read: the tag may have been pushed again since.
            digest, pushed_at = known[tag]
            self.session.execute(
                delete(ContainerImage).where(
                    ContainerImage.organization_id == organization_id,
                    ContainerImage.repository == path,
                    ContainerImage.tag == tag,
                    ContainerImage.digest == digest,
                    ContainerImage.pushed_at == pushed_at,
                )
            )

    def _sync_pins(self, organization_id: uuid.UUID | None, repository: str) -> None:
        """Keep exactly the images that Deploys and artifact versions use, besides the tagged ones.
        Without an organization (a MeteorHub image): those of every organization."""
        prefix = f"{self.settings.registry_public_host}/{repository}:"
        pins = {tag for tag in self.registry.list_tags(repository) if tag.startswith(PIN_PREFIX)}
        # After listing the tags: a Deploy saved meanwhile has its pin already.
        wanted: dict[str, str] = {}
        if organization_id is not None:  # MeteorHub images are used by Compose workloads only
            digests = self.session.scalars(
                select(Deployment.spec["image_digest"].astext).where(
                    Deployment.organization_id == organization_id,
                    Deployment.spec["registry"].astext == "meteorcloud",
                    Deployment.spec["image"].astext.startswith(prefix, autoescape=True),
                )
            )
            wanted = {pin_tag(digest): digest for digest in digests if digest}
            for digest in self._artifact_digests(organization_id, repository):
                wanted[pin_tag(digest)] = digest
        for model in (Deployment, Artifact):  # Compose: also saved stacks that were not deployed yet
            query = select(model.spec["registry_images"]).where(model.spec.has_key("registry_images"))
            if organization_id is not None:
                query = query.where(model.organization_id == organization_id)
            for images in self.session.scalars(query):
                for entry in images or []:
                    image, _, digest = str(entry).partition("@")
                    # The digest goes into registry addresses, and an artifact's spec is what a person sent.
                    if image.startswith(prefix) and _DIGEST_RE.fullmatch(digest):
                        wanted[pin_tag(digest)] = digest
        for tag in pins - wanted.keys():
            self.registry.delete_tag(repository, tag)
        for tag in wanted.keys() - pins:
            if self.registry.digest(repository, wanted[tag]) is not None:
                self.registry.tag(repository, wanted[tag], tag)

    def _erase(self, repository: str) -> None:
        """Untag everything of a deleted organization; garbage collection frees the data."""
        for tag in self.registry.list_tags(repository):
            self.registry.delete_tag(repository, tag)

    def reconcile(self) -> int:
        """Compare every repository with the registry. Returns how many were compared."""
        repositories = set(self.registry.list_repositories())
        for namespace, path in self.session.execute(
            select(RegistryNamespace.name, ContainerImage.repository)
            .join(ContainerImage, ContainerImage.organization_id == RegistryNamespace.organization_id)
            .distinct()
        ):
            repositories.add(f"{namespace}/{path}")
        compared, self.failed = 0, 0
        for repository in sorted(repositories):
            owner = self._owner(repository)
            try:
                if owner is None and self._is_hub(repository):
                    self._sync_pins(None, repository)
                    self.session.commit()
                    compared += 1
                    continue
                if owner is None:
                    if self._is_deleted(repository):
                        self._erase(repository)
                    continue
                self._sync_repository(owner[0], repository, owner[1])
                self._sync_pins(owner[0], repository)
                self.session.commit()
                compared += 1
            except RegistryUnavailableError as exc:
                # One damaged image must not stop the others.
                self.session.rollback()
                self.failed += 1
                logger.warning("Could not compare repository %s: %s", repository, exc)
        return compared

    # --- organization API ---------------------------------------------------

    def _namespace(self, organization_id: uuid.UUID) -> str:
        name = self.session.scalar(
            select(RegistryNamespace.name).where(RegistryNamespace.organization_id == organization_id)
        )
        if name is None:
            raise NotFoundError("image_not_found", "Image was not found.")
        return name

    def list_repositories(
        self, *, actor: User, organization_id: uuid.UUID, search: str | None, page: int, page_size: int
    ) -> Page[ImageRepositoryResponse]:
        membership = self.authz.require_membership(user_id=actor.id, organization_id=organization_id)
        self.authz.require(membership, "image.read")
        where = [ContainerImage.organization_id == organization_id]
        if search:
            where.append(ContainerImage.repository.icontains(search, autoescape=True))
        latest = func.max(ContainerImage.pushed_at)
        rows = self.session.execute(
            select(ContainerImage.repository, func.count(), latest)
            .where(*where)
            .group_by(ContainerImage.repository)
            .order_by(latest.desc(), ContainerImage.repository)
            .offset((page - 1) * page_size)
            .limit(page_size)
        ).all()
        total = self.session.scalar(select(func.count(func.distinct(ContainerImage.repository))).where(*where))
        return Page[ImageRepositoryResponse](
            items=[
                ImageRepositoryResponse(repository=name, tag_count=count, pushed_at=pushed)
                for name, count, pushed in rows
            ],
            total=total or 0,
            page=page,
            page_size=page_size,
        )

    def list_tags(
        self, *, actor: User, organization_id: uuid.UUID, repository: str, page: int, page_size: int
    ) -> Page[ImageTagResponse]:
        membership = self.authz.require_membership(user_id=actor.id, organization_id=organization_id)
        self.authz.require(membership, "image.read")
        where = (ContainerImage.organization_id == organization_id, ContainerImage.repository == repository)
        rows = self.session.execute(
            select(ContainerImage, RegistryToken.name)
            .outerjoin(RegistryToken, RegistryToken.id == ContainerImage.pushed_by_token_id)
            .where(*where)
            .order_by(ContainerImage.pushed_at.desc(), ContainerImage.tag)
            .offset((page - 1) * page_size)
            .limit(page_size)
        ).all()
        items = []
        for image, token_name in rows:
            item = ImageTagResponse.model_validate(image)
            item.pushed_by = token_name
            items.append(item)
        total = self.session.scalar(select(func.count()).select_from(ContainerImage).where(*where))
        return Page[ImageTagResponse](items=items, total=total or 0, page=page, page_size=page_size)

    def delete(self, *, actor: User, organization_id: uuid.UUID, repository: str, tag: str | None) -> None:
        """Remove one tag, or every tag of the repository."""
        membership = self.authz.require_membership(user_id=actor.id, organization_id=organization_id)
        self.authz.require(membership, "image.delete")
        statement = select(ContainerImage).where(
            ContainerImage.organization_id == organization_id, ContainerImage.repository == repository
        )
        if tag is not None:
            statement = statement.where(ContainerImage.tag == tag)
        images = {image.tag: image for image in self.session.scalars(statement)}
        if not images:
            raise NotFoundError("image_not_found", "Image was not found.")
        full_name = f"{self._namespace(organization_id)}/{repository}"
        tags = list(images)
        if tag is None:
            try:
                # Also the tags whose notification was missed, but not what keeps the images of deploys.
                listed = [name for name in self.registry.list_tags(full_name) if not name.startswith(PIN_PREFIX)]
            except RegistryUnavailableError as exc:
                raise AppError("registry_unavailable", str(exc), status_code=503) from exc
            tags += [name for name in listed if name not in images and _TAG_RE.fullmatch(name)]
        # Artifact versions of these images stay deployable: keep their content.
        used = self._artifact_digests(organization_id, full_name)
        for name in tags:
            image = images.get(name)
            try:
                if image is not None and image.digest in used:
                    self.registry.tag(full_name, image.digest, pin_tag(image.digest))
                self.registry.delete_tag(full_name, name)
            except RegistryUnavailableError as exc:
                self.session.rollback()
                raise AppError("registry_unavailable", str(exc), status_code=503) from exc
            if image is not None:
                self.session.delete(image)
            self.audit.record(
                actor=actor,
                organization_id=organization_id,
                action="image.delete",
                resource_type="image",
                resource_id=image.id if image is not None else None,
                metadata={
                    "repository": repository,
                    "tag": name,
                    # As last seen: the tag may have moved before it was deleted.
                    "catalog_digest": image.digest if image is not None else None,
                },
            )
            self.session.commit()


def _reconcile_with_new_session() -> None:
    from app.core.database import SessionLocal, engine

    # Held on its own connection: reconcile commits after every repository.
    with engine.connect() as lock_connection:
        acquired = lock_connection.scalar(text("SELECT pg_try_advisory_lock(:key)"), {"key": RECONCILE_LOCK_KEY})
        lock_connection.commit()
        if not acquired:
            return
        try:
            with SessionLocal() as session:
                CatalogService(session).reconcile()
        finally:
            # Closing the database session drops the lock too.
            lock_connection.invalidate()


async def run_reconciler(interval_seconds: int) -> None:
    """Reconcile now and every ``interval_seconds`` in a worker thread; errors never stop the loop."""
    while True:
        delay = interval_seconds
        try:
            await asyncio.to_thread(_reconcile_with_new_session)
        except RegistryUnavailableError as exc:
            # Usual at start: the registry starts after the API.
            delay = min(interval_seconds, 60)
            logger.warning("Image reconciliation skipped, trying again in %d s: %s", delay, exc)
        except Exception:
            logger.exception("Image reconciliation failed")
        await asyncio.sleep(delay)
