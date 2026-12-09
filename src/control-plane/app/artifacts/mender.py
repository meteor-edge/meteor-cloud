"""Read the header of a Mender artifact (``.mender``) at upload, before it is stored.

A ``.mender`` file is a tar: ``version`` (``{"format": "mender", "version": 3}``), ``manifest``,
optionally ``manifest.sig``, then ``header.tar[.gz|.xz|.zst]`` and the big payload
(``data/0000.tar…``) last. The header holds ``header-info``: the ``artifact_name`` the device
reports once the new OS runs, and the board names (``device_type``) it is built for. So only
the start of the upload is read; the rest streams to storage as before.
"""

from __future__ import annotations

import gzip
import io
import json
import lzma
import tarfile
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any, BinaryIO

# The header comes long before the payload: a few KiB, more with many scripts.
HEAD_BYTES = 4 * 1024 * 1024
_HEADER_INFO_BYTES = 1024 * 1024


class MenderError(ValueError):
    """The file is not a Mender artifact, or its header cannot be read."""


@dataclass(frozen=True)
class MenderHeader:
    artifact_name: str
    device_types: list[str]


class _PrefixedReader(io.RawIOBase):
    """``prefix`` followed by the rest of ``data``: the upload as it was before the peek."""

    def __init__(self, prefix: bytes, data: BinaryIO) -> None:
        self._prefix = memoryview(prefix)
        self._data = data

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: Any) -> int:
        if self._prefix:
            n = min(len(buffer), len(self._prefix))
            buffer[:n] = self._prefix[:n]
            self._prefix = self._prefix[n:]
            return n
        chunk = self._data.read(len(buffer))
        buffer[: len(chunk)] = chunk
        return len(chunk)


def peek(data: BinaryIO, limit: int = HEAD_BYTES) -> tuple[bytes, BinaryIO]:
    """The first ``limit`` bytes of ``data``, and a reader that still yields all of it."""
    prefix = data.read(limit)
    return prefix, io.BufferedReader(_PrefixedReader(prefix, data))


def _members(prefix: bytes) -> Iterator[tuple[tarfile.TarInfo, tarfile.TarFile]]:
    try:
        with tarfile.open(fileobj=io.BytesIO(prefix), mode="r|") as archive:
            yield from ((member, archive) for member in archive)
    except (tarfile.TarError, EOFError) as exc:
        raise MenderError("it is not a Mender artifact (a .mender file is a tar archive)") from exc


def _read(archive: tarfile.TarFile, member: tarfile.TarInfo, limit: int) -> bytes:
    if not member.isfile() or member.size > limit:
        raise MenderError(f"its {member.name} is too large or not a file")
    stream = archive.extractfile(member)
    if stream is None:  # pragma: no cover - isfile() checked
        raise MenderError(f"its {member.name} cannot be read")
    content = stream.read()
    if len(content) != member.size:
        raise MenderError(f"its {member.name} does not fit in the first {HEAD_BYTES // (1024 * 1024)} MiB")
    return content


def _decompress(name: str, content: bytes) -> bytes:
    try:
        if name.endswith(".gz"):
            return gzip.decompress(content)
        if name.endswith(".xz"):
            return lzma.decompress(content)
        if name.endswith(".zst"):
            try:
                from compression import zstd  # type: ignore[import-not-found]  # Python 3.14+
            except ImportError as exc:
                raise MenderError(
                    "its header is zstd-compressed, which this server cannot read; "
                    "build it with --compression gzip or give artifact_name in the settings"
                ) from exc
            return zstd.decompress(content)
    except (OSError, EOFError, lzma.LZMAError) as exc:
        raise MenderError(f"its {name} is damaged") from exc
    return content


def _header_info(header_tar: bytes) -> dict[str, Any]:
    try:
        with tarfile.open(fileobj=io.BytesIO(header_tar), mode="r:") as inner:
            member = inner.getmember("header-info")
            stream = inner.extractfile(member)
            if stream is None or member.size > _HEADER_INFO_BYTES:
                raise MenderError("its header-info cannot be read")
            info = json.loads(stream.read())
    except KeyError as exc:
        raise MenderError("its header has no header-info") from exc
    except (tarfile.TarError, ValueError) as exc:
        if isinstance(exc, MenderError):
            raise
        raise MenderError("its header-info cannot be read") from exc
    if not isinstance(info, dict):
        raise MenderError("its header-info is not a JSON object")
    return info


def is_mender_artifact(prefix: bytes) -> bool:
    """Whether the file starts like a Mender artifact (its first member is a Mender ``version``)."""
    try:
        for member, archive in _members(prefix):
            if member.name != "version":
                return False
            version = json.loads(_read(archive, member, 4096))
            return isinstance(version, dict) and version.get("format") == "mender"
    except (MenderError, ValueError):
        return False
    return False


def read_header(prefix: bytes) -> MenderHeader:
    """The artifact name and board names of a Mender artifact that starts with ``prefix``.

    Raise MenderError when it is not one, or when its header is not in ``prefix``.
    """
    if not is_mender_artifact(prefix):
        raise MenderError("it is not a Mender artifact (made by mender-convert or mender-artifact)")
    for member, archive in _members(prefix):
        if member.name.startswith("header.tar"):
            info = _header_info(_decompress(member.name, _read(archive, member, HEAD_BYTES)))
            break
        if member.name.startswith("data/"):
            raise MenderError("it has no header before its payload")
    else:
        raise MenderError(f"its header is not in the first {HEAD_BYTES // (1024 * 1024)} MiB")
    # Format 3 nests what an artifact provides and depends on; format 2 keeps them at the top.
    provides = info.get("artifact_provides") if isinstance(info.get("artifact_provides"), dict) else {}
    depends = info.get("artifact_depends") if isinstance(info.get("artifact_depends"), dict) else {}
    name = provides.get("artifact_name") or info.get("artifact_name")
    types = depends.get("device_type") or info.get("device_types_compatible") or []
    if not isinstance(name, str) or not name.strip():
        raise MenderError("its header names no artifact_name")
    if isinstance(types, str):
        types = [types]
    return MenderHeader(
        artifact_name=name.strip(),
        device_types=sorted({str(item).strip() for item in types if str(item).strip()}),
    )
