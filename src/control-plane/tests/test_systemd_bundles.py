"""systemd artifacts: unit files are checked at upload, bundles carry the files a unit runs."""

from __future__ import annotations

import hashlib
import io
import json
import stat
import tarfile
import uuid
import zipfile
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.artifacts.models import Artifact
from app.devices.models import Device
from tests.conftest import auth_header, create_org_with_owner, create_user
from tests.deploy_helpers import deploy, desired
from tests.storage import InMemoryObjectStorage

APP = "/opt/meteor/apps/firstsystemd/current"
# A unit that names the device path itself (still accepted as it is).
UNIT = f"[Unit]\nDescription=Heartbeat\n\n[Service]\nExecStart={APP}/bin/firstsystemd.sh\nRestart=on-failure\n"
# The way people write it: paths relative to the archive.
RELATIVE_UNIT = "[Unit]\nDescription=Heartbeat\n\n[Service]\nExecStart=bin/firstsystemd.sh\nRestart=on-failure\n"
# What the device installs for either.
INSTALLED = (
    "[Unit]\nDescription=Heartbeat\n\n[Service]\n"
    "# Added by MeteorCloud: the app's files, a data folder kept between versions, logs.\n"
    f"WorkingDirectory={APP}\nStateDirectory=firstsystemd\n"
    f"Environment=METEOR_APP_DIR={APP} METEOR_DATA_DIR=/var/lib/firstsystemd PYTHONUNBUFFERED=1\n"
    f"ExecStart={APP}/bin/firstsystemd.sh\nRestart=on-failure\n"
)
SCRIPT = b"#!/usr/bin/env bash\necho hello\n"


def _zip(entries: dict[str, bytes], modes: dict[str, int] | None = None, links: dict[str, str] | None = None) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        for path, data in entries.items():
            info = zipfile.ZipInfo(path)
            mode = (modes or {}).get(path)
            if mode is not None:
                info.create_system = 3
                info.external_attr = (stat.S_IFREG | mode) << 16
            archive.writestr(info, data)
        for path, target in (links or {}).items():
            info = zipfile.ZipInfo(path)
            info.create_system = 3
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            archive.writestr(info, target)
    return out.getvalue()


def _tgz(entries: dict[str, tuple[bytes, int]]) -> bytes:
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as archive:
        for path, (data, mode) in entries.items():
            info = tarfile.TarInfo(path)
            info.size = len(data)
            info.mode = mode
            archive.addfile(info, io.BytesIO(data))
    return out.getvalue()


# The layout people zip up: the unit in a folder of its own, the script without its mode bits.
FIRST = _zip(
    {"bin/firstsystemd.sh": SCRIPT, "systemd/firstsystemd.service": RELATIVE_UNIT.encode(), "README.md": b"hi"}
)


@pytest.fixture
def org(client: TestClient, db_session: Session) -> tuple[Any, dict]:
    owner = create_user(db_session, email="owner@example.com")
    org, _ = create_org_with_owner(db_session, owner)
    return org, auth_header(client, "owner@example.com")


def _upload(
    client: TestClient,
    org: tuple[Any, dict],
    content: bytes,
    *,
    file_name: str = "firstsystemd.zip",
    version: str = "1.0",
    spec: dict | None = None,
):
    org_obj, headers = org
    data = {"name": "firstsystemd", "version": version, "kind": "systemd"}
    if spec is not None:
        data["spec"] = json.dumps(spec)
    return client.post(
        f"/api/v1/organizations/{org_obj.id}/artifacts",
        headers=headers,
        data=data,
        files={"file": (file_name, content, "application/octet-stream")},
    )


def _stored(object_storage: InMemoryObjectStorage, db_session: Session, artifact_id: str) -> bytes:
    row = db_session.get(Artifact, uuid.UUID(artifact_id))
    assert row is not None and row.storage_key
    return object_storage.objects[row.storage_key][0]


def test_bundle_upload_is_checked_and_rewritten(
    client: TestClient, org: tuple[Any, dict], db_session: Session, object_storage: InMemoryObjectStorage
) -> None:
    response = _upload(client, org, FIRST)
    assert response.status_code == 201, response.text
    artifact = response.json()
    spec = artifact["spec"]
    assert spec["unit_name"] == "firstsystemd.service"
    # The script is executable although the zip lost its mode: the unit starts it.
    assert spec["files"] == [
        {"path": "README.md", "size_bytes": 2, "sha256": hashlib.sha256(b"hi").hexdigest()},
        {
            "path": "bin/firstsystemd.sh",
            "size_bytes": len(SCRIPT),
            "sha256": hashlib.sha256(SCRIPT).hexdigest(),
            "executable": True,
        },
    ]
    assert artifact["file_name"] == "firstsystemd.zip"
    stored = _stored(object_storage, db_session, artifact["id"])
    assert hashlib.sha256(stored).hexdigest() == artifact["checksum_sha256"]
    with zipfile.ZipFile(io.BytesIO(stored)) as archive:
        entries = {info.filename: (archive.read(info), info.external_attr >> 16) for info in archive.infolist()}
    # The unit at the root under its unit name, then the files; modes the device can trust.
    assert list(entries) == ["firstsystemd.service", "README.md", "bin/firstsystemd.sh"]
    # Its paths are the device's, and it gets the app and data folders.
    assert entries["firstsystemd.service"] == (INSTALLED.encode(), stat.S_IFREG | 0o644)
    assert entries["bin/firstsystemd.sh"] == (SCRIPT, stat.S_IFREG | 0o755)
    assert entries["README.md"][1] == stat.S_IFREG | 0o644

    # The same bundle uploaded again is the same zip, byte for byte; so is one written with device paths.
    again = _upload(client, org, FIRST, version="1.1").json()
    assert again["checksum_sha256"] == artifact["checksum_sha256"]
    absolute = _zip({"bin/firstsystemd.sh": SCRIPT, "systemd/firstsystemd.service": UNIT.encode(), "README.md": b"hi"})
    assert _upload(client, org, absolute, version="1.2").json()["checksum_sha256"] == artifact["checksum_sha256"]


def test_tar_gz_bundle_keeps_executable_bits_and_drops_a_top_folder(client: TestClient, org: tuple[Any, dict]) -> None:
    unit = f"[Service]\nExecStart=/usr/bin/python3 {APP}/app.py\nEnvironment=PYTHONPATH={APP}/lib\n"
    archive = _tgz(
        {
            "firstsystemd/firstsystemd.service": (unit.encode(), 0o644),
            "firstsystemd/app.py": (b"print('hi')\n", 0o644),
            "firstsystemd/lib/pkg/__init__.py": (b"", 0o644),
            "firstsystemd/tools/helper": (b"\x7fELF...", 0o644),
            "firstsystemd/tools/run": (b"echo", 0o750),
        }
    )
    response = _upload(client, org, archive, file_name="firstsystemd.tar.gz")
    assert response.status_code == 201, response.text
    files = {item["path"]: item.get("executable", False) for item in response.json()["spec"]["files"]}
    assert files == {"app.py": False, "lib/pkg/__init__.py": False, "tools/helper": True, "tools/run": True}


@pytest.mark.parametrize(
    ("content", "file_name", "message"),
    [
        (b"\x7fELF\x00\x01binary", "firstsystemd", "binary"),
        (b"[Unit]\nDescription=x\n", "x.service", "[Service]"),
        (b"\xff\xfe[Service]", "x.service", "UTF-8"),
        (_zip({"bin/run.sh": SCRIPT}), "x.zip", "no .service file"),
        (_zip({"a.service": UNIT.encode(), "b.service": UNIT.encode()}), "x.zip", "more than one .service"),
        (
            _zip({"firstsystemd.service": b"[Service]\nExecStart=/bin/true\n", "bin/run.sh": SCRIPT}),
            "x.zip",
            "does not run anything from the archive",
        ),
        (
            _zip({"firstsystemd.service": b"[Service]\nExecStart=/home/me/app/bin/run.sh\n", "bin/run.sh": SCRIPT}),
            "x.zip",
            "write ExecStart=bin/run.sh",
        ),
        (
            _zip({"firstsystemd.service": f"[Service]\nExecStart={APP}-old/run.sh\n".encode(), "run.sh": SCRIPT}),
            "x.zip",
            "write ExecStart=run.sh",
        ),
        (
            _zip({"firstsystemd.service": b"[Service]\nExecStart=bin/nope.sh\n", "bin/run.sh": SCRIPT}),
            "x.zip",
            "the archive has no file bin/nope.sh",
        ),
        (_zip({"firstsystemd.service": UNIT.encode(), "bin/other.sh": SCRIPT}), "x.zip", "not in the archive"),
        (
            _zip({"firstsystemd.service": UNIT.encode()}, links={"bin/firstsystemd.sh": "/etc/shadow"}),
            "x.zip",
            "a link",
        ),
        (_zip({"firstsystemd.service": UNIT.encode(), "../evil": SCRIPT}), "x.zip", "cannot leave"),
        (_zip({"firstsystemd.service": UNIT.encode(), "/etc/evil": SCRIPT}), "x.zip", "relative"),
        (_zip({"firstsystemd.service": b"[Service]\n\x00", "bin/firstsystemd.sh": SCRIPT}), "x.zip", "binary"),
        (_zip({"MeteorCLI.service": UNIT.encode(), "bin/firstsystemd.sh": SCRIPT}), "x.zip", "not a unit name"),
        (_zip({"meteorcli-x.service": UNIT.encode(), "bin/firstsystemd.sh": SCRIPT}), "x.zip", "device agent"),
    ],
)
def test_upload_refuses_what_a_device_could_not_run(
    client: TestClient, org: tuple[Any, dict], content: bytes, file_name: str, message: str
) -> None:
    response = _upload(client, org, content, file_name=file_name)
    assert response.status_code == 422, response.text
    error = response.json()["error"]
    assert error["code"] == "invalid_systemd_artifact"
    assert message in error["message"]


def test_the_spec_cannot_bring_its_own_files(client: TestClient, org: tuple[Any, dict]) -> None:
    forged = {"unit_name": "firstsystemd.service", "files": [{"path": "x", "size_bytes": 1, "sha256": "0" * 64}]}
    for content in (FIRST, UNIT.encode()):
        response = _upload(client, org, content, spec=forged)
        assert response.status_code == 422
        assert response.json()["error"]["code"] == "invalid_artifact_spec"


def test_spec_unit_name_names_the_bundle_unit(client: TestClient, org: tuple[Any, dict]) -> None:
    unit = "[Service]\nExecStart=/opt/meteor/apps/heartbeat/current/bin/firstsystemd.sh\n"
    archive = _zip({"systemd/firstsystemd.service": unit.encode(), "bin/firstsystemd.sh": SCRIPT})
    response = _upload(client, org, archive, spec={"unit_name": "heartbeat.service", "start": False})
    assert response.status_code == 201, response.text
    assert response.json()["spec"]["unit_name"] == "heartbeat.service"
    assert response.json()["spec"]["start"] is False
    # A unit written with relative paths takes any name.
    renamed = _upload(client, org, FIRST, version="2", spec={"unit_name": "heartbeat.service"})
    assert renamed.status_code == 201, renamed.text
    # One written with another name's device paths is refused.
    absolute = _zip({"firstsystemd.service": UNIT.encode(), "bin/firstsystemd.sh": SCRIPT})
    wrong = _upload(client, org, absolute, version="3", spec={"unit_name": "heartbeat.service"})
    assert wrong.status_code == 422
    assert "write ExecStart=bin/firstsystemd.sh" in wrong.json()["error"]["message"]


def test_archive_with_only_a_unit_is_a_unit_file(
    client: TestClient, org: tuple[Any, dict], db_session: Session, object_storage: InMemoryObjectStorage
) -> None:
    unit = b"[Service]\nExecStart=/bin/true\n"
    response = _upload(client, org, _zip({"x/demo.service": unit}))
    assert response.status_code == 201, response.text
    artifact = response.json()
    assert artifact["spec"] == {"unit_name": "demo.service", "start": True}
    assert _stored(object_storage, db_session, artifact["id"]) == unit


def test_plain_unit_upload_still_works(client: TestClient, org: tuple[Any, dict]) -> None:
    response = _upload(client, org, UNIT.encode(), file_name="firstsystemd.service", spec={"unit_name": "a.service"})
    assert response.status_code == 201, response.text
    assert response.json()["spec"] == {"unit_name": "a.service", "start": True}


def test_new_version_keeps_the_bundle_files(client: TestClient, org: tuple[Any, dict]) -> None:
    org_obj, headers = org
    source = _upload(client, org, FIRST).json()
    url = f"/api/v1/organizations/{org_obj.id}/artifacts/{source['id']}/versions"
    copied = client.post(url, headers=headers, json={"version": "1.1", "spec": {"start": False}})
    assert copied.status_code == 201, copied.text
    spec = copied.json()["spec"]
    assert spec["files"] == source["spec"]["files"] and spec["unit_name"] == "firstsystemd.service"
    assert spec["start"] is False
    renamed = client.post(url, headers=headers, json={"version": "1.2", "spec": {"unit_name": "other.service"}})
    assert renamed.status_code == 422 and renamed.json()["error"]["code"] == "invalid_artifact_spec"
    forged = client.post(url, headers=headers, json={"version": "1.3", "spec": {"files": []}})
    assert forged.status_code == 422
    cleared = client.post(url, headers=headers, json={"version": "1.4", "spec": None})
    assert cleared.status_code == 201 and cleared.json()["spec"]["files"] == source["spec"]["files"]


def _register(client: TestClient, org: tuple[Any, dict], mac: str, name: str) -> dict:
    org_obj, headers = org
    token = client.post(
        f"/api/v1/organizations/{org_obj.id}/registration-tokens", headers=headers, json={"name": name}
    ).json()["token"]
    return client.post("/api/v1/agent/register", json={"token": token, "mac_addresses": [mac], "name": name}).json()


def test_deploy_signs_the_files_and_skips_agents_without_bundles(
    client: TestClient, org: tuple[Any, dict], db_session: Session
) -> None:
    org_obj, headers = org
    artifact = _upload(client, org, FIRST).json()
    new = _register(client, org, "aa:bb:cc:dd:ee:01", "new-agent")
    old = _register(client, org, "aa:bb:cc:dd:ee:02", "old-agent")
    silent = _register(client, org, "aa:bb:cc:dd:ee:03", "silent-agent")
    for device_id, features in ((new["device_id"], ["systemd_bundle"]), (old["device_id"], ["host_access"])):
        row = db_session.get(Device, uuid.UUID(device_id))
        assert row is not None
        row.metadata_ = {"capabilities": {"systemd": True, "deploy_kinds": ["systemd"], "deploy_features": features}}
    # silent-agent never said what it supports.
    row = db_session.get(Device, uuid.UUID(silent["device_id"]))
    assert row is not None
    row.metadata_ = {}
    db_session.commit()

    refused = client.post(
        f"/api/v1/organizations/{org_obj.id}/deployments",
        headers=headers,
        json={
            "artifact_id": artifact["id"],
            "target": {"device_ids": [new["device_id"]]},
            "overrides": {"unit_name": "x.service"},
        },
    )
    assert refused.status_code == 422, refused.text
    assert refused.json()["error"]["code"] == "override_not_allowed"

    created = deploy(client, org_obj.id, headers, artifact, [new["device_id"], old["device_id"], silent["device_id"]])
    rows = {row["device_id"]: row for row in created["devices"]}
    assert rows[old["device_id"]]["status"] == "skipped"
    assert "too old" in rows[old["device_id"]]["last_error"]
    assert rows[silent["device_id"]]["status"] == "skipped"
    assert "has not reported" in rows[silent["device_id"]]["last_error"]
    item = desired(client, {"Authorization": f"Bearer {new['device_token']}"})
    assert item["spec"]["files"] == artifact["spec"]["files"]
    assert item["artifact_sha256"] == artifact["checksum_sha256"]


def _inspect(client: TestClient, org: tuple[Any, dict], content: bytes, file_name: str = "firstsystemd.zip", **form):
    org_obj, headers = org
    return client.post(
        f"/api/v1/organizations/{org_obj.id}/artifacts/systemd/inspect",
        headers=headers,
        data=form,
        files={"file": (file_name, content, "application/octet-stream")},
    )


def test_inspect_shows_the_files_and_the_unit_the_device_installs(
    client: TestClient, org: tuple[Any, dict], db_session: Session
) -> None:
    response = _inspect(client, org, FIRST)
    assert response.status_code == 200, response.text
    found = response.json()
    assert found["kind"] == "bundle"
    assert found["unit_path"] == "systemd/firstsystemd.service"
    assert found["unit_name"] == "firstsystemd.service"
    assert found["app_dir"] == APP
    assert found["data_dir"] == "/var/lib/firstsystemd"
    assert found["unit"] == RELATIVE_UNIT
    assert found["files"] == [
        {"path": "README.md", "size_bytes": 2, "executable": False},
        {"path": "bin/firstsystemd.sh", "size_bytes": len(SCRIPT), "executable": True},
    ]
    assert "".join(line["text"] + "\n" for line in found["lines"]) == INSTALLED
    rewritten = [line for line in found["lines"] if line["change"] == "rewritten"]
    assert rewritten == [
        {"text": f"ExecStart={APP}/bin/firstsystemd.sh", "change": "rewritten", "was": "ExecStart=bin/firstsystemd.sh"}
    ]
    assert [line["text"] for line in found["lines"] if line["change"] == "added"][1:] == [
        f"WorkingDirectory={APP}",
        "StateDirectory=firstsystemd",
        f"Environment=METEOR_APP_DIR={APP} METEOR_DATA_DIR=/var/lib/firstsystemd PYTHONUNBUFFERED=1",
    ]
    assert found["problems"] == [] and found["warnings"] == []
    # Nothing was saved.
    assert db_session.query(Artifact).count() == 0


def test_inspect_lists_every_problem_instead_of_refusing(client: TestClient, org: tuple[Any, dict]) -> None:
    unit = b"[Service]\nExecStart=/home/me/Firstsystemd/bin/firstsystemd.sh\nEnvironmentFile=conf/missing.env\n"
    archive = _zip({"systemd/firstsystemd.service": unit, "bin/firstsystemd.sh": SCRIPT, "Bin/x": b"", "bin/X": b""})
    found = _inspect(client, org, archive).json()
    assert [path["path"] for path in found["files"]] == ["Bin/x", "bin/X", "bin/firstsystemd.sh"]
    problems = "\n".join(found["problems"])
    assert "EnvironmentFile=conf/missing.env: the archive has no file conf/missing.env." in problems
    # The unit uses the env file path, so the program is a warning, not the only problem.
    assert any("write ExecStart=bin/firstsystemd.sh" in text for text in found["problems"] + found["warnings"])
    # The same file is refused at upload with the first problem.
    assert _upload(client, org, archive).status_code == 422

    # A file that is not a bundle at all: the one problem that stops the reading.
    broken = _inspect(client, org, b"PK\x03\x04 not really", file_name="x.zip").json()
    assert broken["kind"] == "bundle" and len(broken["problems"]) == 1 and broken["files"] == []


def test_inspect_a_unit_file(client: TestClient, org: tuple[Any, dict]) -> None:
    found = _inspect(client, org, UNIT.encode(), file_name="firstsystemd.service").json()
    assert found["kind"] == "unit" and found["problems"] == [] and found["files"] == []
    assert found["unit_name"] == "firstsystemd.service"
    named = _inspect(client, org, UNIT.encode(), file_name="Unit (1).service", name="My Camera").json()
    assert named["unit_name"] == "my-camera.service"
    assert [line["text"] for line in found["lines"]] == UNIT.splitlines()
    assert "already on the device" in found["warnings"][0]
    bad = _inspect(client, org, b"[Unit]\n", file_name="x.service").json()
    assert "[Service]" in bad["problems"][0]


def test_inspect_needs_upload_rights(client: TestClient, org: tuple[Any, dict], db_session: Session) -> None:
    org_obj, _ = org
    response = client.post(
        f"/api/v1/organizations/{org_obj.id}/artifacts/systemd/inspect",
        files={"file": ("x.zip", FIRST, "application/octet-stream")},
    )
    assert response.status_code == 401
    create_user(db_session, email="stranger@example.com")
    stranger = auth_header(client, "stranger@example.com")
    response = client.post(
        f"/api/v1/organizations/{org_obj.id}/artifacts/systemd/inspect",
        headers=stranger,
        files={"file": ("x.zip", FIRST, "application/octet-stream")},
    )
    assert response.status_code in (403, 404)


@pytest.mark.parametrize(
    ("line", "installed"),
    [
        ("ExecStart=bin/run.sh --flag", f"ExecStart={APP}/bin/run.sh --flag"),
        ("ExecStart=./bin/run.sh", f"ExecStart={APP}/bin/run.sh"),
        ("ExecStart=-run.sh", f"ExecStart=-{APP}/run.sh"),
        ("ExecStartPre=+bin/run.sh", f"ExecStartPre=+{APP}/bin/run.sh"),
        ("ExecStart=/usr/bin/python3 app/main.py", f"ExecStart=/usr/bin/python3 {APP}/app/main.py"),
        ('ExecStart="bin/my tool" "app/my file.py"', f'ExecStart="{APP}/bin/my tool" "{APP}/app/my file.py"'),
        # A bare name not in the archive is a command the device looks up; one that is a file of it is it.
        ("ExecStart=python3 main.py", f"ExecStart=python3 {APP}/main.py"),
        ("ExecStart=python3 -m http.server", "ExecStart=python3 -m http.server"),
        ("ExecStart=/usr/bin/env FOO=bar/baz bin/run.sh", f"ExecStart=/usr/bin/env FOO=bar/baz {APP}/bin/run.sh"),
        ("WorkingDirectory=app", f"WorkingDirectory={APP}/app"),
        ("WorkingDirectory=.", f"WorkingDirectory={APP}"),
        ("EnvironmentFile=-conf/app.env", f"EnvironmentFile=-{APP}/conf/app.env"),
    ],
)
def test_rewrite_names_archive_paths_on_the_device(line: str, installed: str) -> None:
    from app.artifacts.systemd_bundles import rewrite_unit

    files = {
        "run.sh": SCRIPT,
        "main.py": b"",
        "bin/run.sh": SCRIPT,
        "bin/my tool": SCRIPT,
        "app/main.py": b"",
        "app/my file.py": b"",
        "conf/app.env": b"",
    }
    unit = f"[Service]\n{line}\nExecStartPost={APP}/run.sh\n"
    lines, problems, _, _ = rewrite_unit(unit, "firstsystemd.service", files)
    assert problems == []
    assert installed in [item.text for item in lines]


def test_rewrite_leaves_other_sections_and_the_units_own_settings() -> None:
    from app.artifacts.systemd_bundles import rewrite_unit

    unit = (
        "[Unit]\nDescription=bin/run.sh\n\n[Service]\nWorkingDirectory=/srv\nStateDirectory=other extra\n"
        "# ExecStart=bin/old.sh\n; see /opt/meteor/apps/x/current/...\nExecStart=bin/run.sh\n\n"
        "[Install]\nWantedBy=multi-user.target\n"
    )
    lines, problems, _, data_dir = rewrite_unit(unit, "x.service", {"bin/run.sh": SCRIPT})
    texts = [item.text for item in lines]
    assert problems == [] and data_dir == "/var/lib/other"
    # Comments and other sections are kept as they are, and a path in a comment is not checked.
    assert "Description=bin/run.sh" in texts and "# ExecStart=bin/old.sh" in texts
    added = [item.text for item in lines if item.change == "added"]
    assert added[1:] == [
        f"Environment=METEOR_APP_DIR={APP.replace('firstsystemd', 'x')} METEOR_DATA_DIR=/var/lib/other "
        "PYTHONUNBUFFERED=1"
    ]


def test_a_manifest_too_large_for_the_device_is_refused() -> None:
    from app.artifacts.stack_bundles import BundleLimits
    from app.artifacts.systemd_bundles import inspect_systemd_upload

    files = {f"lib/{'d' * 200}/{index:04}.py": b"" for index in range(1800)}
    archive = _zip({"x.service": b"[Service]\nExecStart=/usr/bin/python3 lib\n", **files})
    found = inspect_systemd_upload(archive, "x.zip", None, BundleLimits(10**8, 10**8, 2000))
    assert any("too many files" in problem for problem in found.problems)


def test_without_logs_the_output_is_dropped_and_errors_kept(
    client: TestClient, org: tuple[Any, dict], db_session: Session, object_storage: InMemoryObjectStorage
) -> None:
    org_obj, headers = org
    found = _inspect(client, org, FIRST, keep_logs="false").json()
    added = [line["text"] for line in found["lines"] if line["change"] == "added"]
    assert added[-3:] == [
        f"Environment=METEOR_APP_DIR={APP} METEOR_DATA_DIR=/var/lib/firstsystemd",
        "StandardOutput=null",
        "StandardError=journal",
    ]
    response = client.post(
        f"/api/v1/organizations/{org_obj.id}/artifacts",
        headers=headers,
        data={"name": "firstsystemd", "version": "1.0", "kind": "systemd", "keep_logs": "false"},
        files={"file": ("firstsystemd.zip", FIRST, "application/octet-stream")},
    )
    assert response.status_code == 201, response.text
    stored = _stored(object_storage, db_session, response.json()["id"])
    with zipfile.ZipFile(io.BytesIO(stored)) as archive:
        unit = archive.read("firstsystemd.service").decode()
    assert "StandardOutput=null\nStandardError=journal\n" in unit and "PYTHONUNBUFFERED" not in unit

    # The unit's own settings win.
    own = _zip(
        {
            "firstsystemd.service": b"[Service]\nExecStart=bin/run.sh\nStandardOutput=append:/var/log/x.log\n",
            "bin/run.sh": SCRIPT,
        }
    )
    found = _inspect(client, org, own, keep_logs="false").json()
    added = [line["text"] for line in found["lines"] if line["change"] == "added"]
    assert "StandardOutput=null" not in added and "StandardError=journal" in added
    # A unit file is stored as it is.
    plain = _inspect(client, org, UNIT.encode(), file_name="firstsystemd.service", keep_logs="false").json()
    assert any("applies to a zip only" in warning for warning in plain["warnings"])


@pytest.mark.parametrize(
    ("file_name", "name", "unit_name"),
    [
        ("firstsystemd.service", "Heartbeat", "firstsystemd.service"),
        # A name the device would refuse (a browser's "(1)", upper case): the artifact's name.
        ("Camera (1).service", "My Camera", "my-camera.service"),
        ("Unit (1).service", "camera.service ", "camera.service"),
        ("unit.txt", "Ünïcode App", "unicode-app.service"),
    ],
)
def test_a_unit_file_gets_its_unit_name_without_asking(
    client: TestClient, org: tuple[Any, dict], file_name: str, name: str, unit_name: str
) -> None:
    org_obj, headers = org
    response = client.post(
        f"/api/v1/organizations/{org_obj.id}/artifacts",
        headers=headers,
        data={"name": name, "version": "1.0", "kind": "systemd"},
        files={"file": (file_name, UNIT.encode(), "application/octet-stream")},
    )
    assert response.status_code == 201, response.text
    assert response.json()["spec"] == {"unit_name": unit_name, "start": True}


def test_deploying_a_unit_uploaded_without_a_unit_name(
    client: TestClient, org: tuple[Any, dict], db_session: Session
) -> None:
    org_obj, headers = org
    artifact = _upload(client, org, UNIT.encode(), file_name="firstsystemd.service").json()
    # As uploaded before unit names were set at upload.
    row = db_session.get(Artifact, uuid.UUID(artifact["id"]))
    assert row is not None
    row.spec = None
    db_session.commit()
    device = _register(client, org, "aa:bb:cc:dd:ee:09", "pi")
    created = deploy(client, org_obj.id, headers, artifact, [device["device_id"]])
    assert created["devices"][0]["status"] != "skipped", created
    item = desired(client, {"Authorization": f"Bearer {device['device_token']}"})
    assert item["spec"]["unit_name"] == "firstsystemd.service"


def test_a_zip_stored_as_a_unit_file_is_not_deployed(
    client: TestClient, org: tuple[Any, dict], db_session: Session
) -> None:
    org_obj, headers = org
    artifact = _upload(client, org, UNIT.encode(), file_name="firstsystemd.service").json()
    # As a server stored a zip before it read bundles: the zip, no file list.
    row = db_session.get(Artifact, uuid.UUID(artifact["id"]))
    assert row is not None
    row.file_name = "firstsystemd-v2.zip"
    db_session.commit()
    device = _register(client, org, "aa:bb:cc:dd:ee:0a", "pi")
    response = client.post(
        f"/api/v1/organizations/{org_obj.id}/deployments",
        headers=headers,
        json={"artifact_id": artifact["id"], "target": {"device_ids": [device["device_id"]]}},
    )
    assert response.status_code == 422, response.text
    assert "Upload the zip again" in response.text


def test_a_root_level_file_given_to_an_interpreter_is_the_archives() -> None:
    from app.artifacts.systemd_bundles import rewrite_unit

    unit = "[Service]\nExecStart=/usr/bin/python3 -u main.py --port 80\n"
    lines, problems, _, _ = rewrite_unit(unit, "app.service", {"main.py": b"print(1)\n", "80": b""})
    assert problems == []
    text = "\n".join(line.text for line in lines)
    assert "ExecStart=/usr/bin/python3 -u /opt/meteor/apps/app/current/main.py --port" in text


def test_a_unit_too_large_after_the_added_lines_is_a_problem(
    client: TestClient, org: tuple[Any, dict], db_session: Session
) -> None:
    from app.artifacts.systemd_bundles import MAX_UNIT_BYTES

    unit = RELATIVE_UNIT + "#" * (MAX_UNIT_BYTES - len(RELATIVE_UNIT) - 1) + "\n"
    found = _inspect(client, org, _zip({"firstsystemd.service": unit.encode(), "bin/firstsystemd.sh": SCRIPT})).json()
    assert any("with the lines MeteorCloud adds" in problem for problem in found["problems"]), found["problems"]
