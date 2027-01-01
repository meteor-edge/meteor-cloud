"""MeteorHub apps that platform admins ticked, next to the apps shipped in ``catalog/``.

A published app is the same folder as a shipped one (``app.toml``, ``README.md``,
``LICENSE.md``, ``icon.svg``, ``files/``), written from its artifact (from_artifact.py) and kept
packed in PostgreSQL (``hub_published_apps``). README, summary and icon are read from the artifact's
app page, so a correction there shows at once.
It passes the same checks as the shipped catalog, plus a few more: it may not take a shipped
app's broker login, may need only the shipped helper apps, and may not use images built with MeteorCloud.
Under a shipped app's name it is a newer version of that app and replaces it, until
MeteorCloud ships the same or a newer version. Each process unpacks it once into a cache
folder named by its checksum, so the code that renders shipped apps renders it too.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import tempfile
import tomllib
from dataclasses import dataclass, replace
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session, defer

from app.artifacts.app_page import AppPage
from app.artifacts.models import Artifact
from app.hub.archive import read_archive, write_files
from app.hub.catalog import PLATFORM_PREFIX, CatalogError, HubApp, _read_app, app_folder, catalog, check_app
from app.hub.models import HubPublishedApp

_cache_dir: Path | None = None
_parsed: dict[str, HubApp] = {}


def _cache() -> Path:
    """This process's own folder for unpacked apps (made private by mkdtemp)."""
    global _cache_dir
    if _cache_dir is None or not _cache_dir.is_dir():
        _cache_dir = Path(tempfile.mkdtemp(prefix="meteorhub-published-"))
    return _cache_dir


def version_key(version: str) -> tuple[tuple[tuple[int, int | str], ...], ...]:
    """Order of hub versions: numbers as numbers, the app's own version before the revision after "-",
    and "rc1" before the release ("2.5-rc1-1" < "2.5-1" < "2.5-2" < "2.5.1-1" < "2.10-1")."""

    def key(text: str) -> tuple[tuple[int, int | str], ...]:
        parts = re.findall(r"\d+|[a-z]+", text.lower())
        return (*((2, int(part)) if part.isdigit() else (0, part) for part in parts), (1, 0))

    upstream, _, revision = version.partition("-")
    return key(upstream), key(revision)


def manifest_of(files: dict[str, bytes]) -> dict:
    """app.toml, read before the full check (to name the folder); has a valid slug."""
    try:
        raw = tomllib.loads(files["app.toml"].decode("utf-8"))
    except KeyError as exc:
        raise CatalogError("app.toml is missing") from exc
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        raise CatalogError(f"app.toml: {exc}") from exc
    slug = raw.get("slug")
    if not isinstance(slug, str) or not re.fullmatch(r"[a-z][a-z0-9-]{1,40}", slug):
        raise CatalogError("app.toml has no valid slug")
    return raw


def _bus_user(app: HubApp) -> str | None:
    return app.local_bus.user if app.local_bus else None


def check_upload(
    files: dict[str, bytes], others: dict[str, HubApp], into: Path, previous: HubApp | None = None
) -> HubApp:
    """Check an app's files; ``others`` are the published apps it must not clash with,
    ``previous`` the version it replaces, shipped or published. Raises CatalogError listing every problem."""
    shipped = catalog()
    folder = into / manifest_of(files)["slug"]
    write_files(files, folder)
    app = _read_app(folder)
    # Shipped apps are UTF-8 by their tests; an upload is read here first, so it never fails later.
    texts = ["README.md", app.license.file, *(entry.source for entry in app.stack.bundle if entry.template)]
    try:
        for name in texts:
            path = (folder / name).resolve()
            if folder.resolve() in path.parents and path.is_file():
                path.read_text(encoding="utf-8")
        problems = check_app(app, folder)
    except UnicodeDecodeError as exc:
        raise CatalogError(f"{app.slug}: README, license and templates must be UTF-8 text ({exc.reason})") from exc

    def problem(text: str) -> None:
        problems.append(f"{app.slug}: {text}")

    if previous is not None:
        if version_key(app.version) <= version_key(previous.version):
            problem(f"version {app.version} is not newer than {previous.version}")
        old_user = _bus_user(previous)
        if old_user != _bus_user(app):
            # Devices still on the old version log in to their local broker with the old name.
            problem(f"the local bus user must stay {old_user or 'unset'} across versions")

    builtin = shipped.get(app.slug)
    if builtin is not None and builtin.hidden:
        problem(f"{builtin.title} comes with MeteorCloud and other apps need it as it is")
    if app.hidden:
        problem("only shipped apps can be hidden (installed with other apps)")
    own_images = {s.image for s in builtin.stack.services if s.platform_image} if builtin is not None else set()
    for service in app.stack.services:
        if service.platform_image and service.image not in own_images:
            problem(f"{service.name}: only shipped apps use images built with MeteorCloud")
    if app.stack.meteorcloud:
        problem("only the bridge sends to MeteorCloud with the bridge's identity (stack.meteorcloud)")
    # Among them the logins of every app on the local broker, which are the broker's alone.
    filled = [value for service in app.stack.services for value in service.environment.values()]
    filled += [value for variant in app.variants for env in variant.environment.values() for value in env.values()]
    filled = [value.replace("$$", "") for value in filled]  # a plain "$" in Compose, not in a template
    for entry in app.stack.bundle:
        path = (folder / entry.source).resolve()  # as render reads it
        if entry.template and folder.resolve() in path.parents and path.is_file():
            filled.append(path.read_text(encoding="utf-8"))
    if any("${" + PLATFORM_PREFIX in text for text in filled):
        problem(f"only shipped apps get platform values (${{{PLATFORM_PREFIX}...}})")
    # Only the helpers, which no upload replaces: so no app can end up needing itself.
    helpers = [slug for slug, other in shipped.items() if other.hidden]
    for required in app.requires.apps:
        if required not in helpers:
            problem(f"requires {required}; an app can only require {' and '.join(helpers)}")
    if app.local_bus is not None:
        for slug, other in {**shipped, **others}.items():
            if slug != app.slug and other.local_bus is not None and other.local_bus.user == app.local_bus.user:
                problem(f"local bus user {app.local_bus.user} is also {slug}'s")
    if problems:
        raise CatalogError("; ".join(problems))
    return app


@dataclass(frozen=True)
class Entry:
    app: HubApp
    folder: Path
    listed: bool
    published: bool
    # The app page of its artifact, when that is this version.
    page: AppPage | None = None

    @property
    def summary(self) -> str:
        return (self.page.summary if self.page else "") or self.app.summary

    @property
    def readme(self) -> str:
        return (self.page.readme if self.page else "") or (self.folder / "README.md").read_text(encoding="utf-8")

    @property
    def icon(self) -> bytes:
        icon = self.page.icon if self.page else None
        return icon.encode() if icon else (self.folder / "icon.svg").read_bytes()


class HubCatalog:
    """Shipped and published apps together, for one request."""

    def __init__(self, session: Session) -> None:
        self.entries: dict[str, Entry] = {
            slug: Entry(app, app_folder(slug), True, False) for slug, app in catalog().items()
        }
        rows = session.scalars(
            select(HubPublishedApp).options(defer(HubPublishedApp.archive)).order_by(HubPublishedApp.slug)
        )
        for row in rows:
            builtin = self.entries.get(row.slug)
            if builtin is not None:
                # Unticked by a platform admin. The helpers stay: other apps need them.
                self.entries[row.slug] = replace(builtin, listed=row.listed or builtin.app.hidden)
            if row.checksum_sha256 is None:
                continue
            if builtin is not None and version_key(builtin.app.version) >= version_key(row.version):
                continue  # MeteorCloud ships this version or a newer one by now
            try:
                app, folder = stored_app(row)
            except CatalogError:
                continue  # checked on publish; unreadable now only after a format change
            if builtin is not None and (builtin.app.hidden or _bus_user(builtin.app) != _bus_user(app)):
                continue  # published before MeteorCloud took the name for another app
            self.entries[row.slug] = Entry(app, folder, row.listed, True)
        self._read_pages(session)

    def _read_pages(self, session: Session) -> None:
        pages = session.execute(
            select(HubPublishedApp.slug, HubPublishedApp.version, Artifact.app_page).join(
                Artifact, Artifact.id == HubPublishedApp.artifact_id
            )
        )
        for slug, version, page in pages:
            entry = self.entries.get(slug)
            if entry is not None and entry.app.version == version:
                self.entries[slug] = replace(entry, page=AppPage.model_validate(page or {}))

    @property
    def apps(self) -> dict[str, HubApp]:
        return {slug: entry.app for slug, entry in self.entries.items()}

    def folder(self, slug: str) -> Path:
        return self.entries[slug].folder


def stored_app(row: HubPublishedApp) -> tuple[HubApp, Path]:
    """The row's app, unpacked once per process into a folder named by its checksum."""
    cache = _cache()
    assert row.checksum_sha256 is not None
    root = cache / row.checksum_sha256
    folder = root / row.slug
    app = _parsed.get(row.checksum_sha256)
    if app is not None and folder.is_dir():
        return app, folder
    if not folder.is_dir():
        if row.archive is None or hashlib.sha256(row.archive).hexdigest() != row.checksum_sha256:
            raise CatalogError(f"{row.slug}: stored archive does not match its checksum")
        scratch = Path(tempfile.mkdtemp(dir=cache))
        try:
            write_files(read_archive(row.archive), scratch / row.slug)  # the archive is loaded only here, on a miss
            os.rename(scratch, root)
        except OSError:
            pass  # another thread got there first: its copy is the same bytes
        finally:
            shutil.rmtree(scratch, ignore_errors=True)
    app = _read_app(folder)
    _parsed[row.checksum_sha256] = app
    return app, folder
