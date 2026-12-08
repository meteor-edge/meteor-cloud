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
UNIT = f"[Unit]\nDescription=Heartbeat\n\n[Service]\nExecStart={APP}/bin/firstsystemd.sh\nRestart=on-failure\n"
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
FIRST = _zip({"bin/firstsystemd.sh": SCRIPT, "systemd/firstsystemd.service": UNIT.encode(), "README.md": b"hi"})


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
    assert entries["firstsystemd.service"] == (UNIT.encode(), stat.S_IFREG | 0o644)
    assert entries["bin/firstsystemd.sh"] == (SCRIPT, stat.S_IFREG | 0o755)
    assert entries["README.md"][1] == stat.S_IFREG | 0o644

    # The same bundle uploaded again is the same zip, byte for byte.
    again = _upload(client, org, FIRST, version="1.1").json()
    assert again["checksum_sha256"] == artifact["checksum_sha256"]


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
            "does not use",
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
    # The file name says nothing then: the unit refers to the heartbeat directory.
    wrong = _upload(client, org, FIRST, version="2", spec={"unit_name": "heartbeat.service"})
    assert wrong.status_code == 422 and "does not use" in wrong.json()["error"]["message"]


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
    for device_id, features in ((new["device_id"], ["systemd_bundle"]), (old["device_id"], ["host_access"])):
        row = db_session.get(Device, uuid.UUID(device_id))
        assert row is not None
        row.metadata_ = {"capabilities": {"systemd": True, "deploy_kinds": ["systemd"], "deploy_features": features}}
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

    created = deploy(client, org_obj.id, headers, artifact, [new["device_id"], old["device_id"]])
    rows = {row["device_id"]: row for row in created["devices"]}
    assert rows[old["device_id"]]["status"] == "skipped"
    assert "too old" in rows[old["device_id"]]["last_error"]
    item = desired(client, {"Authorization": f"Bearer {new['device_token']}"})
    assert item["spec"]["files"] == artifact["spec"]["files"]
    assert item["artifact_sha256"] == artifact["checksum_sha256"]
