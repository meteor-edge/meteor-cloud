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
only) and ``/opt/meteor/apps/<unit name>/current`` points at the running version. The unit names
its files relative to the archive (``ExecStart=bin/run.sh``); the control plane rewrites them to
that ``current`` path and adds what every bundle unit gets (see ``rewrite_unit``), so people never
write a device path. A unit that already names ``/opt/meteor/apps/<name>/current/...`` works too.

``inspect_systemd_upload`` reads an upload and reports every problem it finds, for the upload
dialog's review step; ``read_systemd_upload`` is the same reading for an upload, refusing one with
a problem.
"""

from __future__ import annotations

import io
import json
import posixpath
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
_EXEC_LINE = re.compile(r"^\s*Exec[A-Za-z]*\s*=\s*[-@:+!|]*(\"[^\"]*\"|'[^']*'|\S+)", re.MULTILINE)
# The [Service] settings that run a command; the first word of the value is the program.
EXEC_KEYS = frozenset(
    {"ExecCondition", "ExecStartPre", "ExecStart", "ExecStartPost", "ExecReload", "ExecStop", "ExecStopPost"}
)
_EXEC_VALUE = re.compile(r"(\s*)([-@:+!|]*)(\"[^\"]*\"|'[^']*'|\S+)(.*)", re.DOTALL)
# A word of a unit line: quoted (it may hold spaces) or not.
_WORD = re.compile(r"\"([^\"]*)\"|'([^']*)'|([^\s\"']+)")
# The spec's files go to the device's helper in one request of at most 512 KiB
# (agent-go internal/localrpc DefaultMaxRequest); this leaves room for the rest of it.
MAX_MANIFEST_BYTES = 400 * 1024
ADDED_COMMENT = "# Added by MeteorCloud: the app's files, a data folder kept between versions, logs."


@dataclass
class UnitLine:
    """A line of the unit the device installs; ``change`` says what the control plane did to it."""

    text: str
    change: str | None = None  # None, "rewritten" or "added"
    was: str | None = None  # the uploaded line, for a rewritten one


@dataclass
class SystemdInspection:
    """An uploaded systemd file, read: what it is, what the device gets, and what is wrong with it."""

    kind: str  # "unit" or "bundle"
    file_name: str
    unit_path: str | None = None  # the unit's path in the archive
    unit_name: str | None = None
    app_dir: str | None = None
    data_dir: str | None = None
    unit: str | None = None  # as uploaded
    lines: list[UnitLine] = field(default_factory=list)  # as installed
    files: list[dict[str, object]] = field(default_factory=list)  # the spec's files
    problems: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    # A bundle's content, for the upload.
    contents: dict[str, bytes] = field(default_factory=dict, repr=False)
    executable: set[str] = field(default_factory=set, repr=False)

    @property
    def installed_unit(self) -> str:
        return "".join(line.text + "\n" for line in self.lines)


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
    data: bytes, file_name: str | None, unit_name: str | None, limits: BundleLimits, *, keep_logs: bool = True
) -> SystemdUpload:
    """Check an uploaded unit file or bundle and return what to store.

    ``unit_name`` is the spec's, if it has one. Raise ValidationAppError
    (``invalid_systemd_artifact``) for anything a device would refuse or could not run.
    """
    found = inspect_systemd_upload(data, file_name, unit_name, limits, keep_logs=keep_logs)
    if found.problems:
        more = len(found.problems) - 1
        raise _invalid(found.problems[0] + (f" ({more} more problem{'s' if more > 1 else ''})" if more else ""))
    if found.kind == "unit":
        if found.unit_path is None:
            # Uploaded as a .service file: stored as it is.
            return SystemdUpload(
                content=data, file_name=found.file_name, content_type="text/plain", unit_name=unit_name
            )
        assert found.unit is not None and found.unit_name is not None
        return SystemdUpload(
            content=found.unit.encode(), file_name=found.unit_name, content_type="text/plain", unit_name=found.unit_name
        )
    assert found.unit_name is not None
    return SystemdUpload(
        content=build_bundle(found.unit_name, found.installed_unit, found.contents, found.executable),
        file_name=f"{found.unit_name.removesuffix('.service')}.zip",
        content_type=BUNDLE_CONTENT_TYPE,
        unit_name=found.unit_name,
        files=found.files,
    )


def inspect_systemd_upload(
    data: bytes, file_name: str | None, unit_name: str | None, limits: BundleLimits, *, keep_logs: bool = True
) -> SystemdInspection:
    """Read an uploaded unit file or bundle; every problem a device would have is in ``problems``.

    ``keep_logs`` False discards what a bundle's program prints, keeping its errors (``rewrite_unit``).

    A problem that stops the reading (an archive that cannot be read, no unit) is the only one.
    """
    if not is_archive(data, file_name):
        found = SystemdInspection(kind="unit", file_name=file_name or "unit.service", unit_name=unit_name)
        try:
            found.unit = check_unit(data, file_name or "The file")
        except ValidationAppError as exc:
            found.problems.append(exc.message)
            return found
        found.lines = [UnitLine(line) for line in found.unit.splitlines()]
        found.warnings.append(
            "A unit file on its own runs programs that are already on the device. To ship your script, Python "
            "app or binary with it, upload a .zip or .tar.gz with the unit and those files."
        )
        if not keep_logs:
            found.warnings.append("A unit file is stored as it is: the logs setting applies to a zip only.")
        return found

    found = SystemdInspection(kind="bundle", file_name=file_name or "bundle.zip")
    try:
        entries = read_entries(data, file_name, limits, what="with a .service unit in it")
        unit_path = _find_unit(entries.files)
    except ValidationAppError as exc:
        found.problems.append(exc.message)
        return found
    files = dict(entries.files)
    found.unit_path = unit_path
    name = unit_name or unit_path.rsplit("/", 1)[-1]
    found.unit_name = name
    problem = unit_name_problem(name)
    if problem:
        found.problems.append(f"{problem}. Name the unit file that way, or give unit_name in the spec.")
    unit_bytes = files.pop(unit_path)
    try:
        found.unit = check_unit(unit_bytes, unit_path)
    except ValidationAppError as exc:
        found.problems.append(exc.message)
    found.contents = files
    found.files = [
        {"path": path, "size_bytes": len(content), "sha256": file_digest(content)}
        for path, content in sorted(files.items())
    ]
    if found.unit is None or problem:
        return found
    if not files:
        # Only the unit: it is a unit file.
        found.kind = "unit"
        found.lines = [UnitLine(line) for line in found.unit.splitlines()]
        return found

    found.problems += _file_problems(files, limits)
    found.app_dir = systemd_app_dir(name)
    found.lines, unit_problems, found.warnings, found.data_dir = rewrite_unit(
        found.unit, name, files, keep_logs=keep_logs
    )
    found.problems += unit_problems
    if len(found.installed_unit.encode()) > MAX_UNIT_BYTES:
        # What the device gets is the rewritten unit; the helper refuses a larger one.
        found.problems.append(
            f"{found.unit_path} is larger than {MAX_UNIT_BYTES} bytes with the lines MeteorCloud adds; make it shorter."
        )
    # Files the unit starts, scripts and binaries run even when the archive lost their mode
    # (a zip made on Windows).
    app_dir = found.app_dir
    commands = {
        program[len(app_dir) + 1 :]
        for match in _EXEC_LINE.finditer(found.installed_unit)
        if (program := _unquote(match[1])[1]).startswith(app_dir + "/")
    }
    found.executable = {
        path
        for path, content in files.items()
        if path in entries.executable or path in commands or content[:2] == b"#!" or content[:4] == b"\x7fELF"
    }
    for item in found.files:
        if item["path"] in found.executable:
            item["executable"] = True
    if len(json.dumps(found.files)) > MAX_MANIFEST_BYTES:
        found.problems.append(
            "The archive has too many files, or paths too long, for the device to check in one request. "
            "Pack the app's files into fewer files (a Python wheel or a tar file the app unpacks, say)."
        )
    return found


def _find_unit(files: dict[str, bytes]) -> str:
    """The unit's path: the one .service file at the root, else the one anywhere."""
    at_root = [path for path in files if "/" not in path and path.endswith(".service")]
    found = at_root or [path for path in files if path.endswith(".service")]
    if not found:
        raise _invalid("The archive has no .service file. Put the unit file in it, next to the files it runs.")
    if len(found) > 1:
        raise _invalid(f"The archive has more than one .service file ({', '.join(sorted(found))}); keep one unit.")
    return found[0]


def _folders(files: dict[str, bytes]) -> set[str]:
    return {"/".join(path.split("/")[:end]) for path in files for end in range(1, path.count("/") + 1)}


def _file_problems(files: dict[str, bytes], limits: BundleLimits) -> list[str]:
    problems: list[str] = []
    if len(files) > limits.max_files:
        problems.append(f"A bundle has at most {limits.max_files} files; this one has {len(files)}.")
    lowered: dict[str, str] = {}
    for path in files:
        problem = bundle_path_problem(path, frozenset())
        if problem:
            problems.append(problem)
        if "/" not in path and path.endswith(".service"):
            problems.append(f"{path}: a bundle has one unit; put other .service files in a folder.")
        other = lowered.setdefault(path.lower(), path)
        if other != path:
            problems.append(f"{other} and {path} differ only in upper and lower case.")
    problems += [f"{path} is a file and a folder." for path in sorted(set(files) & _folders(files))]
    return problems


def _relative(token: str) -> str | None:
    """A path in the archive that ``token`` names relative to it (``bin/run.sh``, ``./run.sh``), or None."""
    if not token or token.startswith(("/", "~", "%", "$", '"', "'")) or "://" in token:
        return None
    path = posixpath.normpath(token)
    if path == ".":
        return ""
    if path.startswith("../") or path == "..":
        return None
    return path


def rewrite_unit(
    text: str, name: str, files: dict[str, bytes], *, keep_logs: bool = True
) -> tuple[list[UnitLine], list[str], list[str], str]:
    """The unit a device installs for a bundle, its problems, its warnings and its data folder.

    In [Service], a path relative to the archive becomes the path on the device:
    - the program of an Exec line (``ExecStart=bin/run.sh``, or ``run.sh`` for a file at the root:
      a bare name that is not in the archive is a command the device looks up, like ``python3``);
    - an argument of an Exec line that is a file or folder of the archive (``app/main.py``);
    - ``WorkingDirectory=`` and ``EnvironmentFile=``.
    Then the [Service] section gets, after its header (so the unit's own settings win):
    ``WorkingDirectory=`` the app's folder unless the unit sets one, ``StateDirectory=<name>``
    unless it sets one, and ``Environment=METEOR_APP_DIR=... METEOR_DATA_DIR=...``.
    Logs are what the program prints: the journal keeps and rotates them, and the console shows
    them. With ``keep_logs`` the environment also has ``PYTHONUNBUFFERED=1`` (Python's output
    shows at once); without, ``StandardOutput=null`` and ``StandardError=journal`` (unless the
    unit sets them) drop the output but keep the errors.
    Every path under the app's folder the unit names must be in the archive.
    """
    app_dir = systemd_app_dir(name)
    app = name.removesuffix(".service")
    folders = _folders(files)
    problems: list[str] = []
    warnings: list[str] = []
    lines: list[UnitLine] = []
    section = ""
    service_at: int | None = None
    has_workdir = False
    has_stdout = has_stderr = False
    state_dir: str | None = None
    uses_bundle = False

    def device_path(path: str) -> str:
        return f"{app_dir}/{path}" if path else app_dir

    for raw in text.splitlines():
        stripped = raw.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            section = stripped[1:-1]
            lines.append(UnitLine(raw))
            if section == "Service" and service_at is None:
                service_at = len(lines)
            continue
        if section != "Service" or "=" not in raw or stripped.startswith(("#", ";")):
            lines.append(UnitLine(raw))
            continue
        key, value = raw.split("=", 1)
        key = key.strip()
        new = value
        if key in EXEC_KEYS:
            new = _rewrite_exec(key, value, files, folders, app_dir, problems, warnings)
        elif key == "WorkingDirectory" and value.strip():
            has_workdir = True
            prefix, path = _dash(value.strip())
            relative = _relative(path)
            if relative is not None:
                if relative and relative not in folders:
                    problems.append(f"WorkingDirectory={path}: the archive has no folder {relative}.")
                else:
                    new = prefix + device_path(relative)
        elif key == "EnvironmentFile" and value.strip():
            prefix, path = _dash(value.strip())
            relative = _relative(path)
            if relative is not None:
                if relative not in files:
                    problems.append(f"EnvironmentFile={path}: the archive has no file {relative}.")
                else:
                    new = prefix + device_path(relative)
        elif key == "StandardOutput":
            has_stdout = True
        elif key == "StandardError":
            has_stderr = True
        elif key == "StateDirectory" and value.split() and state_dir is None:
            state_dir = value.split()[0].split(":", 1)[0]
        if new != value:
            uses_bundle = True
            lines.append(UnitLine(f"{key}={new}", change="rewritten", was=raw))
        else:
            lines.append(UnitLine(raw))

    # Paths under the app's folder, written out or rewritten, are in the archive.
    for line in lines:
        if line.text.lstrip().startswith(("#", ";")):
            continue  # systemd ignores comments, and so does this check
        for path in _app_paths(line.text, app_dir):
            uses_bundle = True
            if path and path not in files and path not in folders:
                problems.append(f"The unit uses {app_dir}/{path}, which is not in the archive.")
    if not uses_bundle and warnings:
        # It runs a path elsewhere that ends like one of the archive's files: that was meant.
        problems += warnings
        warnings = []
    elif not uses_bundle and not problems:
        example = next((path for path in sorted(files) if files[path][:2] == b"#!"), sorted(files)[0])
        problems.append(
            f"{name} does not run anything from the archive. Name its files relative to the archive, "
            f"for example ExecStart={example}"
        )

    data_dir = f"/var/lib/{state_dir or app}"
    if service_at is not None:
        added = [ADDED_COMMENT]
        if not has_workdir:
            added.append(f"WorkingDirectory={app_dir}")
        if state_dir is None:
            added.append(f"StateDirectory={app}")
        environment = f"Environment=METEOR_APP_DIR={app_dir} METEOR_DATA_DIR={data_dir}"
        added.append(environment + (" PYTHONUNBUFFERED=1" if keep_logs else ""))
        if not keep_logs:
            # What it prints is dropped; errors stay in the journal (StandardError would
            # follow StandardOutput).
            if not has_stdout:
                added.append("StandardOutput=null")
            if not has_stderr:
                added.append("StandardError=journal")
        lines[service_at:service_at] = [UnitLine(line, change="added") for line in added]
    return lines, list(dict.fromkeys(problems)), list(dict.fromkeys(warnings)), data_dir


def _app_paths(text: str, app_dir: str) -> list[str]:
    """The paths under ``app_dir`` a unit line names (``""`` for the folder itself), quoted or not.

    ``/opt/meteor/apps/x/current-old`` is not under ``/opt/meteor/apps/x/current``.
    """
    found = []
    for match in _WORD.finditer(text):
        word = next(group for group in match.groups() if group is not None)
        for hit in re.finditer(re.escape(app_dir) + r"(?![^/;])", word):
            found.append(word[hit.end() :].split(";", 1)[0].strip("/"))
    return found


def _unquote(word: str) -> tuple[str, str]:
    """The quote around a word (or ``""``) and the word without it."""
    if len(word) >= 2 and word[0] == word[-1] and word[0] in "\"'":
        return word[0], word[1:-1]
    return "", word


def _dash(value: str) -> tuple[str, str]:
    """A ``-`` prefix (ignore when missing) and the path after it."""
    return ("-", value[1:]) if value.startswith("-") else ("", value)


def _rewrite_exec(
    key: str,
    value: str,
    files: dict[str, bytes],
    folders: set[str],
    app_dir: str,
    problems: list[str],
    warnings: list[str],
) -> str:
    """An Exec line's value with its archive paths on the device (see ``rewrite_unit``)."""
    match = _EXEC_VALUE.fullmatch(value)
    if not match:
        return value
    space, prefix, word, rest = match.groups()
    quote, program = _unquote(word)
    relative = _relative(program)
    if relative is not None and ("/" in program or relative in files):
        if relative in files:
            word = f"{quote}{app_dir}/{relative}{quote}"
        elif relative in folders or not relative:
            problems.append(f"{key}={program}: {relative or 'the archive'} is a folder, not a program.")
        else:
            problems.append(f"{key}={program}: the archive has no file {relative}.")
    elif program.startswith("/") and not program.startswith(app_dir + "/"):
        shipped = next((path for path in sorted(files) if program.endswith("/" + path)), None)
        if shipped:
            warnings.append(
                f"{key} runs {program}, which is not in the archive: the device runs that path as "
                f"written. To run the archive's {shipped}, write {key}={shipped}"
            )
    out = []
    at = 0
    for found in _WORD.finditer(rest):
        quote, token = _unquote(found[0])
        path = _relative(token)
        # A bare word is the archive's only when it names one of its files (python3 main.py).
        if path and (path in files or ("/" in token and path in folders)):
            out.append(rest[at : found.start()] + f"{quote}{app_dir}/{path}{quote}")
            at = found.end()
    return space + prefix + word + "".join(out) + rest[at:]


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
