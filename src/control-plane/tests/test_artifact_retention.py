"""Keep the last N versions, and where an artifact runs (issue #165, PR F)."""

from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.artifacts.models import Artifact
from app.artifacts.repository import ArtifactRepository
from app.audit.models import AuditEvent
from app.tenancy.models import OrganizationRole
from tests.conftest import add_member, auth_header, create_user
from tests.deploy_helpers import make_artifact
from tests.storage import InMemoryObjectStorage
from tests.test_deployment_rollback import _deploy
from tests.test_deployments import _register_device, _report, _setup_release


def _versions(db_session: Session, name: str = "camera-agent") -> list[str]:
    db_session.expire_all()
    return sorted(a.version for a in db_session.scalars(select(Artifact).where(Artifact.name == name)))


def _stack(client: TestClient, org_id, headers, version: str, *, name: str = "camera-stack") -> dict:
    """An artifact version with a file of its own (an image has none)."""
    return make_artifact(client, org_id, headers, name=name, version=version, kind="docker_compose")


def _same_file(client: TestClient, org_id, headers, source: dict, version: str) -> dict:
    response = client.post(
        f"/api/v1/organizations/{org_id}/artifacts/{source['id']}/versions", headers=headers, json={"version": version}
    )
    assert response.status_code == 201, response.text
    return response.json()


def _prune(client: TestClient, org_id, headers, artifact_id, **body):
    return client.post(f"/api/v1/organizations/{org_id}/artifacts/{artifact_id}/prune", headers=headers, json=body)


def test_prune_keeps_the_newest_and_the_deployed(
    client: TestClient, db_session: Session, object_storage: InMemoryObjectStorage
) -> None:
    org, headers, token, _ = _setup_release(client, db_session)
    versions = [_stack(client, org.id, headers, version) for version in ("1.2.0", "2.0", "2.1", "2.2", "2.3")]
    device = _register_device(client, token, name="keep", mac="aa:bb:cc:dd:70:01")
    _deploy(client, org.id, headers, versions[1], [device["device_id"]])  # 2.0 was deployed
    # A version made from 2.1 shares its file.
    shared = _same_file(client, org.id, headers, versions[2], "2.3-b")
    assert len(_versions(db_session, "camera-stack")) == 6
    objects = len(object_storage.objects)

    dry = _prune(client, org.id, headers, versions[-1]["id"], keep=2)
    assert dry.status_code == 200, dry.text
    body = dry.json()
    assert body["dry_run"] is True
    # Newest two: 2.3-b and 2.3. Of the rest, 2.0 was deployed.
    assert sorted(item["version"] for item in body["deleted"]) == ["1.2.0", "2.1", "2.2"]
    assert [(item["version"], item["reason"]) for item in body["kept"]] == [("2.0", "deployed")]
    assert len(_versions(db_session, "camera-stack")) == 6

    done = _prune(client, org.id, headers, versions[0]["id"], keep=2, dry_run=False).json()
    assert done["dry_run"] is False
    assert _versions(db_session, "camera-stack") == ["2.0", "2.3", "2.3-b"]
    # 2.1's file stays: 2.3-b still uses it. 1.2.0 and 2.2 had their own.
    assert shared["id"] in {str(a.id) for a in db_session.scalars(select(Artifact))}
    assert len(object_storage.objects) == objects - 2
    event = db_session.scalar(select(AuditEvent).where(AuditEvent.action == "artifact.prune"))
    assert event is not None and sorted(event.metadata_["deleted_versions"]) == ["1.2.0", "2.1", "2.2"]


def test_prune_needs_artifact_delete(client: TestClient, db_session: Session) -> None:
    org, _, _, v1 = _setup_release(client, db_session)
    operator = create_user(db_session, email="op@example.com")
    add_member(db_session, org, operator, OrganizationRole.OPERATOR)
    response = _prune(client, org.id, auth_header(client, "op@example.com"), v1["id"], keep=1)
    assert response.status_code == 403
    assert _prune(client, org.id, auth_header(client, "owner@example.com"), v1["id"], keep=0).status_code == 422


def test_running_devices_lists_every_version_newest_deploy_first(client: TestClient, db_session: Session) -> None:
    org, headers, token, v1 = _setup_release(client, db_session)
    v2 = make_artifact(
        client, org.id, headers, name="camera-agent", version="2.0", spec={"container_name": "camera-agent"}
    )
    old, new, idle = (
        _register_device(client, token, name=f"run-{name}", mac=f"aa:bb:cc:dd:71:0{index}")
        for index, name in enumerate(("old", "new", "idle"))
    )
    _deploy(client, org.id, headers, v1, [old["device_id"]])
    _report(client, old, v1, health="healthy")
    latest = _deploy(client, org.id, headers, v2, [new["device_id"]])
    _report(client, new, v2, health="healthy")

    response = client.get(f"/api/v1/organizations/{org.id}/artifacts/{v1['id']}/devices", headers=headers)
    assert response.status_code == 200, response.text
    rows = response.json()
    assert [(row["device_name"], row["version"]) for row in rows] == [("run-new", "2.0"), ("run-old", "1.2.0")]
    assert rows[0]["deployment_id"] == latest["id"] and rows[0]["workload_key"] == "camera-agent"
    assert idle["device_id"] not in {row["device_id"] for row in rows}


def test_prune_deletes_only_what_the_preview_listed(client: TestClient, db_session: Session) -> None:
    org, headers, _, v1 = _setup_release(client, db_session)  # camera-agent 1.2.0
    spec = {"container_name": "camera-agent"}
    for n in range(2):
        make_artifact(client, org.id, headers, name="camera-agent", version=f"2.{n}", spec=spec)
    preview = _prune(client, org.id, headers, v1["id"], keep=2).json()
    assert [item["version"] for item in preview["deleted"]] == ["1.2.0"]
    shown = [item["id"] for item in preview["deleted"]]

    # A new upload after the preview: keep=2 would now also delete 2.0, which nobody approved.
    make_artifact(client, org.id, headers, name="camera-agent", version="2.2", spec=spec)
    changed = _prune(client, org.id, headers, v1["id"], keep=2, dry_run=False, expected_ids=shown)
    assert changed.status_code == 409, changed.text
    assert changed.json()["error"]["code"] == "prune_preview_changed"
    assert _versions(db_session) == ["1.2.0", "2.0", "2.1", "2.2"]

    # Confirming what a fresh preview shows works.
    fresh = [item["id"] for item in _prune(client, org.id, headers, v1["id"], keep=2).json()["deleted"]]
    done = _prune(client, org.id, headers, v1["id"], keep=2, dry_run=False, expected_ids=fresh)
    assert done.status_code == 200, done.text
    assert _versions(db_session) == ["2.1", "2.2"]


def _delete_all(client: TestClient, org_id, headers, artifact_id, **params):
    return client.delete(
        f"/api/v1/organizations/{org_id}/artifacts/{artifact_id}",
        headers=headers,
        params={"all_versions": True, **params},
    )


def test_delete_all_versions_removes_the_artifact_and_its_files(
    client: TestClient, db_session: Session, object_storage: InMemoryObjectStorage
) -> None:
    org, headers, _, _ = _setup_release(client, db_session)
    v1, v2 = (_stack(client, org.id, headers, version) for version in ("1.2.0", "2.0"))
    _same_file(client, org.id, headers, v2, "2.0-b")
    other = _stack(client, org.id, headers, "1.0", name="other-stack")
    before = set(object_storage.objects)
    other_key = db_session.get(Artifact, uuid.UUID(other["id"])).storage_key
    camera_keys = {a.storage_key for a in db_session.scalars(select(Artifact).where(Artifact.name == "camera-stack"))}

    operator = create_user(db_session, email="op@example.com")
    add_member(db_session, org, operator, OrganizationRole.OPERATOR)
    assert _delete_all(client, org.id, auth_header(client, "op@example.com"), v1["id"]).status_code == 403

    # The user confirmed two versions; a third was saved since: nothing goes.
    changed = _delete_all(client, org.id, headers, v2["id"], expected_count=2)
    assert changed.status_code == 409 and changed.json()["error"]["code"] == "artifact_versions_changed"
    assert len(_versions(db_session, "camera-stack")) == 3

    response = _delete_all(client, org.id, headers, v2["id"], expected_count=3)
    assert response.status_code == 204, response.text
    assert _versions(db_session, "camera-stack") == []
    # 1.2.0 and 2.0 had their own files (2.0-b shared 2.0's); other-stack keeps its own.
    assert len(camera_keys) == 2 and other_key not in camera_keys
    assert set(object_storage.objects) == before - camera_keys
    assert other_key in object_storage.objects
    assert other["id"] in {str(a.id) for a in db_session.scalars(select(Artifact))}
    event = db_session.scalar(select(AuditEvent).where(AuditEvent.action == "artifact.delete"))
    assert event is not None and sorted(event.metadata_["deleted_versions"]) == ["1.2.0", "2.0", "2.0-b"]


def test_delete_all_versions_deletes_nothing_when_one_was_deployed(client: TestClient, db_session: Session) -> None:
    org, headers, token, v1 = _setup_release(client, db_session)
    make_artifact(
        client, org.id, headers, name="camera-agent", version="2.0", spec={"container_name": "camera-agent"}
    )
    device = _register_device(client, token, name="kept", mac="aa:bb:cc:dd:72:01")
    _deploy(client, org.id, headers, v1, [device["device_id"]])

    response = _delete_all(client, org.id, headers, v1["id"])
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "artifact_in_use" and "1.2.0" in response.json()["error"]["message"]
    assert _versions(db_session) == ["1.2.0", "2.0"]


def test_delete_all_versions_maps_a_deploy_that_started_meanwhile_to_in_use(
    client: TestClient, db_session: Session, object_storage: InMemoryObjectStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    org, headers, _, _ = _setup_release(client, db_session)
    v1 = _stack(client, org.id, headers, "1.0")
    before = set(object_storage.objects)
    assert db_session.get(Artifact, uuid.UUID(v1["id"])).storage_key in before

    def deployed_meanwhile(self, artifact) -> None:
        # The flush of the delete meets a deployment row committed after the check.
        raise IntegrityError("DELETE FROM artifacts", {}, Exception("foreign key"))

    monkeypatch.setattr(ArtifactRepository, "delete", deployed_meanwhile)
    response = _delete_all(client, org.id, headers, v1["id"])
    assert response.status_code == 409, response.text
    assert response.json()["error"]["code"] == "artifact_in_use"
    assert set(object_storage.objects) == before
    assert _versions(db_session, "camera-stack") == ["1.0"]
