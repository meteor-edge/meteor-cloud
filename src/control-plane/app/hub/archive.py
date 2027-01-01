"""An app folder packed for storage (``.tar.gz``), and read again."""

from __future__ import annotations

import gzip
import io
import tarfile
import zlib
from collections.abc import Iterator
from pathlib import Path, PurePosixPath
from typing import IO

from app.hub.catalog import CatalogError

MAX_ARCHIVE_BYTES = 5 * 1024 * 1024
MAX_UNPACKED_BYTES = 20 * 1024 * 1024
MAX_FILES = 300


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
    """The archive's files: regular files only, no path that leaves the app folder, within the size limits."""
    if len(data) > MAX_ARCHIVE_BYTES:
        raise CatalogError(f"the archive is over {MAX_ARCHIVE_BYTES // (1024 * 1024)} MB")
    found: dict[str, bytes] = {}
    total = 0
    try:
        for name, size, source in _tar_files(data):
            total += size
            if total > MAX_UNPACKED_BYTES:
                raise CatalogError(f"the app is over {MAX_UNPACKED_BYTES // (1024 * 1024)} MB unpacked")
            found[name] = source.read(size)
    except (tarfile.TarError, zlib.error, OSError, EOFError) as exc:
        raise CatalogError("the archive is damaged") from exc
    return check_files(found)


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
