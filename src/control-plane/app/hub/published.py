"""MeteorHub apps published by platform admins, next to the apps shipped in ``catalog/``.

A published app is the same folder as a shipped one (``app.toml``, ``README.md``,
``LICENSE.md``, ``icon.svg``, ``files/``), uploaded as a ``.tar.gz`` and kept in PostgreSQL
(``hub_published_apps``). It passes the same checks as the shipped catalog, plus a few more:
it may not take a shipped app's name or broker login, may need only shipped apps, and may not
use images built with MeteorCloud. Each process unpacks it once into a cache folder named by
its checksum, so the code that renders shipped apps renders it too.
"""

from __future__ import annotations

import hashlib
import io
import os
import re
import shutil
import tarfile
import tempfile
import tomllib
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from sqlalchemy import select
from sqlalchemy.orm import Session, defer

from app.hub.catalog import CatalogError, HubApp, _read_app, app_folder, catalog, check_app
from app.hub.models import HubPublishedApp

MAX_ARCHIVE_BYTES = 5 * 1024 * 1024
MAX_UNPACKED_BYTES = 20 * 1024 * 1024
MAX_FILES = 300
_cache_dir: Path | None = None
_parsed: dict[str, HubApp] = {}


def _cache() -> Path:
    """This process's own folder for unpacked apps (made private by mkdtemp)."""
    global _cache_dir
    if _cache_dir is None or not _cache_dir.is_dir():
        _cache_dir = Path(tempfile.mkdtemp(prefix="meteorhub-published-"))
    return _cache_dir


def version_key(version: str) -> tuple[tuple[int, int | str], ...]:
    """Order of hub versions ("2.5.13-1" < "2.5.13-2" < "2.10.0-1"): numbers as numbers."""
    return tuple((0, int(part)) if part.isdigit() else (1, part) for part in re.split(r"[.+_-]", version))


def unpack(data: bytes, into: Path) -> None:
    """Write the archive's files under ``into``: regular files and folders only, no path that
    leaves it, within the size limits. One top folder is dropped (``my-app/app.toml``)."""
    if len(data) > MAX_ARCHIVE_BYTES:
        raise CatalogError(f"the archive is over {MAX_ARCHIVE_BYTES // (1024 * 1024)} MB")
    try:
        archive = tarfile.open(fileobj=io.BytesIO(data), mode="r:gz")
    except (tarfile.TarError, OSError, EOFError) as exc:
        raise CatalogError("the upload is not a .tar.gz archive") from exc
    with archive:
        try:
            members = archive.getmembers()
        except (tarfile.TarError, OSError, EOFError) as exc:
            raise CatalogError("the archive is damaged") from exc
        if len(members) > MAX_FILES:
            raise CatalogError(f"the archive has more than {MAX_FILES} entries")
        paths: list[tuple[tarfile.TarInfo, PurePosixPath]] = []
        for member in members:
            name = member.name.removeprefix("./").rstrip("/")
            if not name or name == ".":
                continue
            path = PurePosixPath(name)
            if path.is_absolute() or ".." in path.parts or "\\" in name or "\x00" in name:
                raise CatalogError(f"{member.name}: paths must stay inside the app folder")
            if not (member.isfile() or member.isdir()):
                raise CatalogError(f"{member.name}: only files and folders are allowed (no links or devices)")
            paths.append((member, path))
        tops = {path.parts[0] for _, path in paths}
        strip = len(tops) == 1 and not any(path == PurePosixPath("app.toml") for _, path in paths)
        total = 0
        for member, path in paths:
            if strip:
                path = PurePosixPath(*path.parts[1:]) if len(path.parts) > 1 else None
                if path is None:
                    continue
            target = into.joinpath(*path.parts)
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            total += member.size
            if total > MAX_UNPACKED_BYTES:
                raise CatalogError(f"the app is over {MAX_UNPACKED_BYTES // (1024 * 1024)} MB unpacked")
            source = archive.extractfile(member)
            if source is None:
                raise CatalogError(f"{member.name}: cannot be read")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(source.read(member.size + 1)[: member.size])


def manifest_of(data: bytes) -> dict:
    """The archive's app.toml, read before the full check (to name the folder); has a valid slug."""
    with tempfile.TemporaryDirectory() as scratch:
        unpack(data, Path(scratch))
        try:
            raw = tomllib.loads((Path(scratch) / "app.toml").read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise CatalogError("app.toml is missing") from exc
        except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
            raise CatalogError(f"app.toml: {exc}") from exc
    slug = raw.get("slug")
    if not isinstance(slug, str) or not slug or "/" in slug or slug.startswith("."):
        raise CatalogError("app.toml has no valid slug")
    return raw


def check_upload(data: bytes, others: dict[str, HubApp], into: Path, previous: HubApp | None = None) -> HubApp:
    """Unpack and check an uploaded app; ``others`` are the published apps it must not clash with,
    ``previous`` the version it replaces. Raises CatalogError listing every problem."""
    shipped = catalog()
    folder = into / manifest_of(data)["slug"]
    folder.mkdir(parents=True)
    unpack(data, folder)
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
            problem(f"version {app.version} is not newer than the published {previous.version}")
        old_user = previous.local_bus.user if previous.local_bus else None
        new_user = app.local_bus.user if app.local_bus else None
        if old_user != new_user:
            # Devices still on the old version log in to their local broker with the old name.
            problem(f"the local bus user must stay {old_user or 'unset'} across versions")

    if app.slug in shipped:
        problem("the name is a shipped app's; pick another slug")
    if app.hidden:
        problem("only shipped apps can be hidden (installed with other apps)")
    for service in app.stack.services:
        if service.platform_image:
            problem(f"{service.name}: only shipped apps use images built with MeteorCloud")
    for required in app.requires.apps:
        if required not in shipped:
            problem(f"requires {required}, which is not a shipped app")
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
            if row.slug in self.entries:
                continue  # a shipped app took the name later: the shipped one wins
            try:
                app, folder = _cached(row)
            except CatalogError:
                continue  # checked on publish; unreadable now only after a format change
            self.entries[row.slug] = Entry(app, folder, row.listed, True)

    @property
    def apps(self) -> dict[str, HubApp]:
        return {slug: entry.app for slug, entry in self.entries.items()}

    def folder(self, slug: str) -> Path:
        return self.entries[slug].folder


def _cached(row: HubPublishedApp) -> tuple[HubApp, Path]:
    """The row's app, unpacked once per process into a folder named by its checksum."""
    cache = _cache()
    root = cache / row.checksum_sha256
    folder = root / row.slug
    app = _parsed.get(row.checksum_sha256)
    if app is not None and folder.is_dir():
        return app, folder
    if not folder.is_dir():
        if hashlib.sha256(row.archive).hexdigest() != row.checksum_sha256:
            raise CatalogError(f"{row.slug}: stored archive does not match its checksum")
        scratch = Path(tempfile.mkdtemp(dir=cache))
        try:
            unpack(row.archive, scratch / row.slug)  # the archive is loaded only here, on a miss
            os.rename(scratch, root)
        except OSError:
            pass  # another thread got there first: its copy is the same bytes
        finally:
            shutil.rmtree(scratch, ignore_errors=True)
    app = _read_app(folder)
    _parsed[row.checksum_sha256] = app
    return app, folder
