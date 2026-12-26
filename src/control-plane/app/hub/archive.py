"""An app folder as an upload (``.zip`` or ``.tar.gz``) or as files, and packed for storage."""

from __future__ import annotations

import gzip
import io
import re
import stat
import tarfile
import zipfile
import zlib
from collections.abc import Iterator
from pathlib import Path, PurePosixPath
from typing import IO

from app.hub.catalog import CatalogError

MAX_ARCHIVE_BYTES = 5 * 1024 * 1024
MAX_UNPACKED_BYTES = 20 * 1024 * 1024
MAX_FILES = 300
# What macOS and Windows add to a zip.
_JUNK = re.compile(r"(^|/)(__MACOSX(/|$)|\.DS_Store$|Thumbs\.db$|__pycache__(/|$))")


def _path(name: str) -> PurePosixPath | None:
    """A path inside the app folder; None for the folder itself."""
    path = PurePosixPath(name)
    if path.is_absolute() or ".." in path.parts or "\\" in name or "\x00" in name:
        raise CatalogError(f"{name}: paths must stay inside the app folder")
    return path if path.parts else None


def _tar_files(data: bytes) -> Iterator[tuple[str, int, IO[bytes]]]:
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
        for count, member in enumerate(archive):
            if count >= MAX_FILES:
                raise CatalogError(f"the archive has more than {MAX_FILES} entries")
            if member.isdir():
                continue
            if not member.isfile():
                raise CatalogError(f"{member.name}: only files and folders are allowed (no links or devices)")
            source = archive.extractfile(member)
            if source is None:
                raise CatalogError(f"{member.name}: cannot be read")
            yield member.name, member.size, source


def _zip_files(data: bytes) -> Iterator[tuple[str, int, IO[bytes]]]:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        members = archive.infolist()
        if len(members) > MAX_FILES:
            raise CatalogError(f"the archive has more than {MAX_FILES} entries")
        for member in members:
            if member.is_dir():
                continue
            kind = stat.S_IFMT(member.external_attr >> 16)
            if kind not in (0, stat.S_IFREG):
                raise CatalogError(f"{member.filename}: only files and folders are allowed (no links or devices)")
            with archive.open(member) as source:
                yield member.filename, member.file_size, source


def check_files(files: dict[str, bytes]) -> dict[str, bytes]:
    """The files under clean paths, within the limits."""
    if len(files) > MAX_FILES:
        raise CatalogError(f"the app has more than {MAX_FILES} files")
    out: dict[str, bytes] = {}
    for name, content in files.items():
        path = _path(name)
        if path is None:
            raise CatalogError("a file has no name")
        if len(path.parts) > 10 or any(len(part.encode()) > 200 for part in path.parts):
            raise CatalogError(f"{name[:80]}...: the path is too long")
        out[str(path)] = content
    if sum(len(content) for content in out.values()) > MAX_UNPACKED_BYTES:
        raise CatalogError(f"the app is over {MAX_UNPACKED_BYTES // (1024 * 1024)} MB unpacked")
    for name in out:
        if any(str(parent) in out for parent in PurePosixPath(name).parents):
            raise CatalogError(f"{name}: a file and a folder have the same name")
    return out


def read_archive(data: bytes) -> dict[str, bytes]:
    """The archive's files: regular files only, no path that leaves the app folder, within the
    size limits. One top folder is dropped (``my-app/app.toml``)."""
    if len(data) > MAX_ARCHIVE_BYTES:
        raise CatalogError(f"the archive is over {MAX_ARCHIVE_BYTES // (1024 * 1024)} MB")
    if data[:2] == b"\x1f\x8b":
        members = _tar_files(data)
    elif data[:2] == b"PK":
        members = _zip_files(data)
    else:
        raise CatalogError("the upload is not a .zip or .tar.gz archive")
    found: dict[PurePosixPath, bytes] = {}
    total = 0
    try:
        for name, size, source in members:
            path = _path(name)
            total += size  # also of a skipped file: a .tar.gz is unpacked to get past it
            if total > MAX_UNPACKED_BYTES:
                raise CatalogError(f"the app is over {MAX_UNPACKED_BYTES // (1024 * 1024)} MB unpacked")
            if path is None or _JUNK.search(str(path)):
                continue
            found[path] = source.read(size)
    except CatalogError:
        raise
    except (tarfile.TarError, zipfile.BadZipFile, zlib.error, OSError, EOFError, RuntimeError, ValueError) as exc:
        # RuntimeError: a zip with a password. NotImplementedError is one too (an unknown compression).
        raise CatalogError("the archive is damaged or has a password") from exc
    if PurePosixPath("app.toml") not in found and len({path.parts[0] for path in found}) == 1:
        found = {PurePosixPath(*path.parts[1:]): content for path, content in found.items() if len(path.parts) > 1}
    return check_files({str(path): content for path, content in found.items()})


def read_folder(folder: Path) -> dict[str, bytes]:
    return {
        path.relative_to(folder).as_posix(): path.read_bytes()
        for path in sorted(folder.rglob("*"))
        if path.is_file() and not _JUNK.search(path.relative_to(folder).as_posix())
    }


def write_files(files: dict[str, bytes], into: Path) -> None:
    for name, content in files.items():
        target = into / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)


def pack(files: dict[str, bytes]) -> bytes:
    """A ``.tar.gz`` that is the same bytes for the same files."""
    buffer = io.BytesIO()
    with (
        gzip.GzipFile(fileobj=buffer, mode="wb", mtime=0) as compressed,
        tarfile.open(fileobj=compressed, mode="w") as archive,
    ):
        for name in sorted(files):
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(files[name]), 0o644
            archive.addfile(info, io.BytesIO(files[name]))
    return buffer.getvalue()


def pack_zip(slug: str, files: dict[str, bytes]) -> bytes:
    """The app folder as a ``.zip`` to edit and upload again."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name in sorted(files):
            archive.writestr(f"{slug}/{name}", files[name])
    return buffer.getvalue()
