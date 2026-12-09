"""Stack bundles: a stack's compose.yaml with the files its services mount (configs, html, assets).

A stack with files is stored as one zip: ``compose.yaml`` at the root and every file at its path
relative to the stack root, where Compose's ``./`` mounts point. The zip is written the same way
every time (sorted entries, fixed times and modes), so the same stack always has the same SHA-256.
Devices already unpack Compose zips, verify the artifact's signed checksum and then each file
against the spec's ``files`` list.

Archives people upload (zip or tar.gz) are read here too, defensively: sizes are counted while
reading, not taken from headers, and paths that leave the root, links and devices are refused.
"""

from __future__ import annotations

import base64
import gzip
import hashlib
import io
import re
import stat
import tarfile
import zipfile
from dataclasses import dataclass, field
from typing import BinaryIO

from app.artifacts.kinds import RESERVED_BUNDLE_PATHS, bundle_path_problem
from app.core.exceptions import ValidationAppError

BUNDLE_FILE_NAME = "stack.zip"
BUNDLE_CONTENT_TYPE = "application/zip"
# Entries of a written bundle: 1980-01-01, the earliest time a zip can hold.
_FIXED_TIME = (1980, 1, 1, 0, 0, 0)
# Files at most this big that decode as UTF-8 are shown and edited as text.
TEXT_PREVIEW_BYTES = 256 * 1024
# An entry that inflates more than this many times its packed size is refused (zip bombs),
# once it is past the first megabyte.
MAX_COMPRESSION_RATIO = 200
_RATIO_GRACE_BYTES = 1024 * 1024
# Compose file names looked for in an uploaded archive.
COMPOSE_NAMES = ("compose.yaml", "compose.yml", "docker-compose.yml", "docker-compose.yaml")
# Left out of uploads without a word: operating system leftovers.
_JUNK_PARTS = {"__MACOSX", ".DS_Store", "Thumbs.db", ".git"}
_DOTENV_LINE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_.-]*)\s*=\s*(.*?)\s*$")


@dataclass(frozen=True)
class BundleLimits:
    """How big a bundle may be (STACK_BUNDLE_* settings)."""

    max_bytes: int
    max_file_bytes: int
    max_files: int


@dataclass
class ImportedBundle:
    """What an uploaded archive holds: its Compose file, the other files, and .env files apart."""

    compose_file: str
    compose: str
    files: dict[str, bytes]
    env_files: dict[str, dict[str, str]] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)


def _invalid(message: str) -> ValidationAppError:
    return ValidationAppError("invalid_stack_bundle", message)


@dataclass
class ArchiveEntries:
    """The regular files of an uploaded archive by cleaned path, and which of them are executable."""

    files: dict[str, bytes]
    executable: set[str] = field(default_factory=set)


def file_digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def manifest(files: dict[str, bytes]) -> list[dict[str, object]]:
    """The spec's ``files`` list: path, size and SHA-256 of each file, by path."""
    return [
        {"path": path, "size_bytes": len(data), "sha256": file_digest(data)} for path, data in sorted(files.items())
    ]


def check_files(files: dict[str, bytes], limits: BundleLimits) -> None:
    """Paths and sizes of a bundle's files; ValidationAppError for the first problem."""
    if len(files) > limits.max_files:
        raise _invalid(f"A stack has at most {limits.max_files} files; this one has {len(files)}.")
    total = 0
    for path, data in files.items():
        problem = bundle_path_problem(path)
        if problem:
            raise _invalid(problem)
        if len(data) > limits.max_file_bytes:
            raise _invalid(f"{path} is {len(data)} bytes; a stack file has at most {limits.max_file_bytes} bytes.")
        total += len(data)
    if total > limits.max_bytes:
        raise _invalid(f"The stack's files are {total} bytes together; at most {limits.max_bytes} bytes.")
    lowered: dict[str, str] = {}
    for path in files:
        other = lowered.setdefault(path.lower(), path)
        if other != path:
            raise _invalid(f"{other} and {path} differ only in upper and lower case.")
    folders = {"/".join(path.split("/")[:end]) for path in files for end in range(1, path.count("/") + 1)}
    clash = sorted(set(files) & folders)
    if clash:
        raise _invalid(f"{clash[0]} is a file and a folder.")


def build_bundle(compose: str, files: dict[str, bytes]) -> bytes:
    """The zip devices get: compose.yaml first, then the files by path; the same bytes for the same stack."""
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for path, data in [("compose.yaml", compose.encode()), *sorted(files.items())]:
            info = zipfile.ZipInfo(path, date_time=_FIXED_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.create_system = 3  # Unix: the mode below is read by the agent's unzip
            info.external_attr = (stat.S_IFREG | 0o644) << 16
            archive.writestr(info, data)
    return out.getvalue()


def read_bundle(data: bytes) -> dict[str, bytes]:
    """The files of a bundle this module wrote (without compose.yaml)."""
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        return {
            info.filename: archive.read(info)
            for info in archive.infolist()
            if not info.is_dir() and info.filename != "compose.yaml"
        }


def as_text(data: bytes) -> str | None:
    """The file as text when it is small UTF-8 without NUL characters, else None (shown as binary)."""
    if len(data) > TEXT_PREVIEW_BYTES or b"\x00" in data:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def decode_content(path: str, content_base64: str) -> bytes:
    try:
        return base64.b64decode(content_base64, validate=True)
    except ValueError as exc:
        raise _invalid(f"{path}: the content is not base64.") from exc


def encode_content(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _quoted_value(value: str) -> str:
    """The text of a quoted .env value: it ends at the first unescaped closing quote (a
    comment may follow), and a backslash escapes the quote or another backslash."""
    quote, out, at = value[0], [], 1
    while at < len(value):
        char = value[at]
        if char == "\\" and at + 1 < len(value) and value[at + 1] in (quote, "\\"):
            out.append(value[at + 1])
            at += 2
            continue
        if char == quote:
            break
        out.append(char)
        at += 1
    return "".join(out)


def parse_dotenv(text: str) -> dict[str, str]:
    """KEY=VALUE lines of a .env file (quotes taken off, comments and blank lines skipped)."""
    values: dict[str, str] = {}
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        match = _DOTENV_LINE.match(line)
        if match is None:
            continue
        value = match[2]
        if value[:1] in ("'", '"'):
            value = _quoted_value(value)
        elif " #" in value:
            value = value.split(" #", 1)[0].rstrip()
        values[match[1]] = value
    return values


# ------------------------------------------------------------------ uploads


class _Budget:
    """Counts what an archive inflates to, entry by entry and in total."""

    def __init__(self, limits: BundleLimits) -> None:
        self.limits = limits
        self.total = 0
        self.entries = 0

    def entry(self, name: str) -> None:
        """Count a file (folders are not counted)."""
        self.entries += 1
        # The compose file and .env files come on top of the stack's files.
        if self.entries > self.limits.max_files + 10:
            raise _invalid(f"The archive has more than {self.limits.max_files} files.")

    def read(self, name: str, stream: BinaryIO, packed: int | None) -> bytes:
        cap = min(self.limits.max_file_bytes, self.limits.max_bytes - self.total)
        chunks: list[bytes] = []
        size = 0
        while True:
            chunk = stream.read(64 * 1024)
            if not chunk:
                break
            size += len(chunk)
            if size > cap:
                if size > self.limits.max_file_bytes:
                    raise _invalid(f"{name} is larger than {self.limits.max_file_bytes} bytes.")
                raise _invalid(f"The archive unpacks to more than {self.limits.max_bytes} bytes.")
            if packed is not None and size > _RATIO_GRACE_BYTES and size > max(packed, 1) * MAX_COMPRESSION_RATIO:
                raise _invalid(f"{name} inflates more than {MAX_COMPRESSION_RATIO} times: refused as a zip bomb.")
            chunks.append(chunk)
        self.total += size
        return b"".join(chunks)


def _entry_path(name: str) -> str | None:
    """The cleaned path of an archive entry, None for junk to skip; ValidationAppError when it leaves the root."""
    if "\\" in name or name.startswith("/") or re.match(r"^[A-Za-z]:", name):
        raise _invalid(f"{name}: archive paths must be relative, with / between folders.")
    parts = [part for part in name.split("/") if part not in ("", ".")]
    if ".." in parts:
        raise _invalid(f"{name}: archive paths cannot leave the archive (..).")
    if not parts or any(part in _JUNK_PARTS or part.startswith("._") for part in parts):
        return None
    return "/".join(parts)


def _read_zip(data: bytes, budget: _Budget) -> ArchiveEntries:
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise _invalid("The file is not a zip or tar.gz archive.") from exc
    out: dict[str, bytes] = {}
    executable: set[str] = set()
    with archive:
        for info in archive.infolist():
            path = _entry_path(info.filename)
            mode = info.external_attr >> 16
            if path is None or info.is_dir():
                continue
            budget.entry(info.filename)
            if info.create_system == 3 and stat.S_IFMT(mode) and not stat.S_ISREG(mode):
                kind = "a link" if stat.S_ISLNK(mode) else "not a regular file"
                raise _invalid(f"{info.filename} is {kind}; an archive may hold regular files only.")
            if info.flag_bits & 0x1:
                raise _invalid(f"{info.filename} is encrypted.")
            try:
                with archive.open(info) as stream:
                    content = budget.read(path, stream, info.compress_size)
            except (zipfile.BadZipFile, NotImplementedError, EOFError) as exc:
                raise _invalid(f"{info.filename} could not be read: {exc}") from exc
            if path in out:
                raise _invalid(f"{path} is in the archive twice.")
            out[path] = content
            # Only a zip written on Unix keeps the mode bits.
            if info.create_system == 3 and mode & 0o111:
                executable.add(path)
    return ArchiveEntries(out, executable)


class _CappedReader(io.RawIOBase):
    """Stops a gzip stream that inflates past the cap before tarfile buffers it."""

    def __init__(self, stream: BinaryIO, cap: int) -> None:
        self.stream = stream
        self.cap = cap
        self.seen = 0

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: bytearray) -> int:  # type: ignore[override]
        data = self.stream.read(len(buffer))
        self.seen += len(data)
        if self.seen > self.cap:
            raise _invalid(f"The archive unpacks to more than {self.cap} bytes.")
        buffer[: len(data)] = data
        return len(data)


def _read_tar(data: bytes, budget: _Budget) -> ArchiveEntries:
    # Headers and padding come on top of the files: 1 KiB per entry is plenty.
    cap = budget.limits.max_bytes + (budget.limits.max_files + 10) * 1024 + 10240
    if len(data) > _RATIO_GRACE_BYTES and cap > len(data) * MAX_COMPRESSION_RATIO:
        cap = len(data) * MAX_COMPRESSION_RATIO
    raw: BinaryIO = io.BytesIO(data)
    if data[:2] == b"\x1f\x8b":
        raw = io.BufferedReader(_CappedReader(gzip.GzipFile(fileobj=io.BytesIO(data)), cap))  # type: ignore[arg-type]
    out: dict[str, bytes] = {}
    executable: set[str] = set()
    try:
        with tarfile.open(fileobj=raw, mode="r|") as archive:
            for member in archive:
                path = _entry_path(member.name)
                if member.isdir() or (path is None and not (member.issym() or member.islnk())):
                    continue
                budget.entry(member.name)
                if not member.isreg():
                    kind = "a link" if member.issym() or member.islnk() else "not a regular file"
                    raise _invalid(f"{member.name} is {kind}; an archive may hold regular files only.")
                stream = archive.extractfile(member)
                if stream is None or path is None:
                    continue
                content = budget.read(path, stream, None)
                if path in out:
                    raise _invalid(f"{path} is in the archive twice.")
                out[path] = content
                if member.mode & 0o111:
                    executable.add(path)
    except (tarfile.TarError, EOFError, OSError, gzip.BadGzipFile) as exc:
        raise _invalid(f"The tar archive could not be read: {exc}") from exc
    return ArchiveEntries(out, executable)


def is_archive(data: bytes, file_name: str | None) -> bool:
    """Whether an upload looks like a zip or tar(.gz) rather than a single file."""
    name = (file_name or "").lower()
    return (
        data[:4] in (b"PK\x03\x04", b"PK\x05\x06")
        or data[:2] == b"\x1f\x8b"
        or data[257:262] == b"ustar"
        or name.endswith((".zip", ".tar", ".tar.gz", ".tgz"))
    )


def read_entries(data: bytes, file_name: str | None, limits: BundleLimits, *, what: str) -> ArchiveEntries:
    """The files of an uploaded zip or tar(.gz), with one top folder around everything taken off.

    ``what`` ends the message for an upload that is neither ("with a compose.yaml in it").
    """
    if len(data) > limits.max_bytes:
        raise _invalid(f"The archive is larger than {limits.max_bytes} bytes.")
    budget = _Budget(limits)
    name = (file_name or "").lower()
    if data[:4] == b"PK\x03\x04" or data[:4] == b"PK\x05\x06" or name.endswith(".zip"):
        read = _read_zip(data, budget)
    elif data[:2] == b"\x1f\x8b" or data[257:262] == b"ustar" or name.endswith((".tar", ".tar.gz", ".tgz")):
        read = _read_tar(data, budget)
    else:
        raise _invalid(f"Upload a .zip or .tar.gz archive {what}.")
    if not read.files:
        raise _invalid("The archive is empty.")
    # One top folder around everything ("my-stack/compose.yaml"): it is the root.
    tops = {path.split("/", 1)[0] for path in read.files}
    if len(tops) == 1 and all("/" in path for path in read.files):
        top = tops.pop() + "/"
        read = ArchiveEntries(
            {path[len(top) :]: content for path, content in read.files.items()},
            {path[len(top) :] for path in read.executable},
        )
    return read


def read_archive(data: bytes, file_name: str | None, limits: BundleLimits) -> ImportedBundle:
    """The stack in an uploaded zip or tar.gz: exactly one Compose file at the root or in one top folder."""
    entries = read_entries(data, file_name, limits, what="with a compose.yaml in it").files
    found = [path for path in entries if path in COMPOSE_NAMES]
    if not found:
        raise _invalid("The archive has no compose.yaml or docker-compose.yml at its root.")
    if len(found) > 1:
        raise _invalid(f"The archive has more than one Compose file ({', '.join(sorted(found))}); keep one.")
    compose_file = found[0]
    try:
        compose = entries.pop(compose_file).decode("utf-8")
    except UnicodeDecodeError as exc:
        raise _invalid(f"{compose_file} is not UTF-8 text.") from exc
    env_files: dict[str, dict[str, str]] = {}
    warnings: list[str] = []
    for path in sorted(entries):
        base = path.rsplit("/", 1)[-1]
        if base == ".env" or base.startswith(".env."):
            # Never shipped as an ordinary file: offered as stack variables or secrets instead.
            content = entries.pop(path)
            try:
                env_files[path] = parse_dotenv(content.decode("utf-8"))
            except UnicodeDecodeError:
                warnings.append(f"{path} was left out: it is not UTF-8 text.")
        elif path in RESERVED_BUNDLE_PATHS:
            warnings.append(f"{path} was left out: the stack's Compose file is {compose_file}.")
            del entries[path]
        elif base in (".dockerignore", ".meteorignore"):
            del entries[path]
    check_files(entries, limits)
    return ImportedBundle(
        compose_file=compose_file, compose=compose, files=entries, env_files=env_files, warnings=warnings
    )
