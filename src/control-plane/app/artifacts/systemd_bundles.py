"""systemd artifacts: a unit file, or a bundle of a unit and the files it runs.

A unit file is stored as uploaded, once it is checked the way the device's helper checks it
(UTF-8 text, a ``[Service]`` section, at most 256 KiB), so a mistake shows at upload and not as a
failed deploy.

A bundle is an uploaded zip or tar.gz with exactly one ``.service`` file (the unit) and the files it
runs: a script, a Python app with its packages, a compiled binary, config. The control plane
stores it as a zip it writes itself: the unit at the root under its unit name, then every other
file at its path, with mode 0755 for executables and 0644 for the rest, fixed times and sorted
entries, so the same bundle always has the same SHA-256. The spec's ``files`` lists each file with
its size, SHA-256 and whether it is executable; the spec is signed, and the device's helper checks
every unpacked file against it.

On the device the files are unpacked into ``/opt/meteor/apps/<unit name>/releases/<id>`` (root
only) and ``/opt/meteor/apps/<unit name>/current`` points at the running version, so the unit
refers to them at a path that stays the same between versions.
"""

from __future__ import annotations

import io
import re
import stat
import zipfile
from dataclasses import dataclass, field

from app.artifacts.kinds import bundle_path_problem, systemd_app_dir, unit_name_problem
from app.artifacts.stack_bundles import BundleLimits, file_digest, is_archive, read_entries
from app.core.exceptions import ValidationAppError

# What the device's helper accepts as a unit file (agent-go internal/helper/systemd.go).
MAX_UNIT_BYTES = 256 * 1024
BUNDLE_CONTENT_TYPE = "application/zip"
_FIXED_TIME = (1980, 1, 1, 0, 0, 0)
# The command of an Exec line: ExecStart=-/opt/meteor/apps/x/current/bin/run.sh --flag
_EXEC_LINE = re.compile(r"^\s*Exec[A-Za-z]*\s*=\s*[-@:+!|]*(\S+)", re.MULTILINE)


@dataclass
class SystemdUpload:
    """What is stored for an uploaded systemd artifact, and what it adds to the spec."""

    content: bytes
    file_name: str
    content_type: str
    # A bundle's unit name: the spec's, or its unit file's name. The spec's for a unit file.
    unit_name: str | None
    # The spec's files for a bundle (path, size_bytes, sha256, executable); empty for a unit file.
    files: list[dict[str, object]] = field(default_factory=list)


def _invalid(message: str) -> ValidationAppError:
    return ValidationAppError("invalid_systemd_artifact", message)


def check_unit(data: bytes, name: str) -> str:
    """The unit file as text; ValidationAppError when the device's helper would refuse it."""
    if len(data) > MAX_UNIT_BYTES:
        raise _invalid(f"{name} is larger than {MAX_UNIT_BYTES} bytes; a unit file is a small text file.")
    if b"\x00" in data:
        raise _invalid(
            f"{name} is not a unit file (it is binary). Upload the .service file itself, or a .zip or .tar.gz "
            "with the unit and the files it runs."
        )
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise _invalid(f"{name} is not UTF-8 text.") from exc
    if not re.search(r"^\s*\[Service\]\s*$", text, re.MULTILINE):
        raise _invalid(f"{name} has no [Service] section.")
    return text


def read_systemd_upload(
    data: bytes, file_name: str | None, unit_name: str | None, limits: BundleLimits
) -> SystemdUpload:
    """Check an uploaded unit file or bundle and return what to store.

    ``unit_name`` is the spec's, if it has one. Raise ValidationAppError
    (``invalid_systemd_artifact``) for anything a device would refuse or could not run.
    """
    if not is_archive(data, file_name):
        check_unit(data, file_name or "The file")
        return SystemdUpload(
            content=data, file_name=file_name or "unit.service", content_type="text/plain", unit_name=unit_name
        )
    try:
        entries = read_entries(data, file_name, limits, what="with a .service unit in it")
    except ValidationAppError as exc:
        raise _invalid(exc.message) from exc
    files, executable = entries.files, entries.executable
    unit_path = _find_unit(files)
    name = unit_name or unit_path.rsplit("/", 1)[-1]
    problem = unit_name_problem(name)
    if problem:
        raise _invalid(f"{problem}. Name the unit file that way, or give unit_name in the spec.")
    text = check_unit(files.pop(unit_path), unit_path)
    if not files:
        # Only the unit: it is a unit file.
        return SystemdUpload(content=text.encode(), file_name=name, content_type="text/plain", unit_name=name)

    _check_files(files, limits)
    app_dir = systemd_app_dir(name)
    _check_references(text, name, app_dir, files)
    # Files the unit starts, scripts and binaries run even when the archive lost their mode
    # (a zip made on Windows).
    commands = {
        match[1][len(app_dir) + 1 :] for match in _EXEC_LINE.finditer(text) if match[1].startswith(app_dir + "/")
    }
    executable = {
        path
        for path, content in files.items()
        if path in executable or path in commands or content[:2] == b"#!" or content[:4] == b"\x7fELF"
    }
    manifest: list[dict[str, object]] = []
    for path, content in sorted(files.items()):
        item: dict[str, object] = {"path": path, "size_bytes": len(content), "sha256": file_digest(content)}
        if path in executable:
            item["executable"] = True
        manifest.append(item)
    return SystemdUpload(
        content=build_bundle(name, text, files, executable),
        file_name=f"{name.removesuffix('.service')}.zip",
        content_type=BUNDLE_CONTENT_TYPE,
        unit_name=name,
        files=manifest,
    )


def _find_unit(files: dict[str, bytes]) -> str:
    """The unit's path: the one .service file at the root, else the one anywhere."""
    at_root = [path for path in files if "/" not in path and path.endswith(".service")]
    found = at_root or [path for path in files if path.endswith(".service")]
    if not found:
        raise _invalid("The archive has no .service file. Put the unit file in it, next to the files it runs.")
    if len(found) > 1:
        raise _invalid(f"The archive has more than one .service file ({', '.join(sorted(found))}); keep one unit.")
    return found[0]


def _check_files(files: dict[str, bytes], limits: BundleLimits) -> None:
    if len(files) > limits.max_files:
        raise _invalid(f"A bundle has at most {limits.max_files} files; this one has {len(files)}.")
    lowered: dict[str, str] = {}
    for path in files:
        problem = bundle_path_problem(path, frozenset())
        if problem:
            raise _invalid(problem)
        if "/" not in path and path.endswith(".service"):
            raise _invalid(f"{path}: a bundle has one unit; put other .service files in a folder.")
        other = lowered.setdefault(path.lower(), path)
        if other != path:
            raise _invalid(f"{other} and {path} differ only in upper and lower case.")
    folders = {"/".join(path.split("/")[:end]) for path in files for end in range(1, path.count("/") + 1)}
    clash = sorted(set(files) & folders)
    if clash:
        raise _invalid(f"{clash[0]} is a file and a folder.")


def _check_references(text: str, name: str, app_dir: str, files: dict[str, bytes]) -> None:
    """The unit runs something of the bundle, and every bundle path it names is there."""
    folders = {"/".join(path.split("/")[:end]) for path in files for end in range(1, path.count("/") + 1)}
    used = re.findall(re.escape(app_dir) + r"(/[^\s\"';]*)?", text)
    if not used:
        example = next((path for path in sorted(files) if files[path][:2] == b"#!"), sorted(files)[0])
        raise _invalid(
            f"{name} does not use the files next to it. On the device they are in {app_dir}/; "
            f"run them from there, for example ExecStart={app_dir}/{example}"
        )
    for suffix in used:
        path = suffix.strip("/")
        if path and path not in files and path not in folders:
            raise _invalid(f"{name} uses {app_dir}/{path}, which is not in the archive.")


def build_bundle(unit_name: str, unit: str, files: dict[str, bytes], executable: set[str]) -> bytes:
    """The zip devices get: the unit first, then the files by path; the same bytes for the same bundle."""
    out = io.BytesIO()
    entries = [(unit_name, unit.encode(), 0o644)]
    entries += [(path, data, 0o755 if path in executable else 0o644) for path, data in sorted(files.items())]
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for path, data, mode in entries:
            info = zipfile.ZipInfo(path, date_time=_FIXED_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.create_system = 3  # Unix: the mode is part of the entry
            info.external_attr = (stat.S_IFREG | mode) << 16
            archive.writestr(info, data)
    return out.getvalue()


def read_bundle_files(data: bytes, unit_name: str) -> dict[str, bytes]:
    """The files of a bundle this module wrote, without the unit."""
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        return {
            info.filename: archive.read(info)
            for info in archive.infolist()
            if not info.is_dir() and info.filename != unit_name
        }
