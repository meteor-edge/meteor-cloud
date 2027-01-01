"""Artifact versions: packages, new version with changed settings, where versions run (issue #165)."""

from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.artifacts.models import Artifact
from app.audit.models import AuditEvent
from app.deployments.kinds import WorkloadKind
from app.deployments.models import Deployment
from app.deployments.software_models import DeviceSoftware
from app.devices.models import Device
from app.tenancy.models import OrganizationRole
from tests.conftest import add_member, auth_header, create_org_with_owner, create_user
from tests.mender_files import mender_artifact
from tests.storage import InMemoryObjectStorage

UPDATE = mender_artifact("camera-1")
SPEC = '{"artifact_name": "camera-1"}'


def _setup(client: TestClient, db_session: Session):
    owner = create_user(db_session, email="owner@example.com")
    org, _ = create_org_with_owner(db_session, owner)
    return org, auth_header(client, "owner@example.com")


def _upload(client: TestClient, org_id, headers, **fields) -> dict:
    data = {"name": "camera", "version": "1.0", "kind": "os_update", "spec": SPEC, **fields}
    response = client.post(
        f"/api/v1/organizations/{org_id}/artifacts",
        headers=headers,
        data=data,
        files={"file": ("camera.mender", UPDATE, "application/octet-stream")},
    )
    assert response.status_code == 201, response.text
    return response.json()


def _install(db_session: Session, org_id, artifact_id, *, devices: int, name: str = "camera") -> None:
    """Mark the artifact as installed on new devices, through a Deploy."""
    deployment = Deployment(
        organization_id=org_id,
        artifact_id=artifact_id,
        kind=WorkloadKind.OS_UPDATE.value,
        workload_key=name,
        spec={"artifact_name": "camera-1"},
        target={},
        rollout={},
        status="completed",
        provider="native",
    )
    db_session.add(deployment)
    db_session.flush()
    for index in range(devices):
        device = Device(organization_id=org_id, name=f"{name}-{str(artifact_id)[:8]}-{index}")
        db_session.add(device)
        db_session.flush()
        db_session.add(
            DeviceSoftware(
                organization_id=org_id,
                device_id=device.id,
                workload_key=name,
                kind="os_update",
                desired_deployment_id=deployment.id,
                installed_deployment_id=deployment.id,
                desired_spec=deployment.spec,
            )
        )
    db_session.commit()


# --------------------------------------------------------------------- packages
def test_packages_group_versions_under_the_latest(client: TestClient, db_session: Session) -> None:
    org, headers = _setup(client, db_session)
    first = _upload(client, org.id, headers, version="1.0")
    second = _upload(client, org.id, headers, version="1.1")
    # Same name, other kind: a different artifact.
    stack = client.post(
        f"/api/v1/organizations/{org.id}/artifacts/stacks",
        headers=headers,
        json={"name": "camera", "version": "1.0", "services": [{"name": "web", "image": "nginx:alpine"}]},
    )
    assert stack.status_code == 201, stack.text
    # Names group without regard to case.
    _upload(client, org.id, headers, name="CAMERA", version="1.2")
    _install(db_session, org.id, first["id"], devices=2)
    _install(db_session, org.id, second["id"], devices=1)

    url = f"/api/v1/organizations/{org.id}/artifacts/packages"
    page = client.get(url, headers=headers)
    assert page.status_code == 200, page.text
    body = page.json()
    assert body["total"] == 2
    by_kind = {item["kind"]: item for item in body["items"]}
    update = by_kind["os_update"]
    assert update["latest"]["version"] == "1.2"
    assert update["version_count"] == 3
    assert update["device_count"] == 3
    assert by_kind["docker_compose"]["version_count"] == 1
    assert by_kind["docker_compose"]["device_count"] == 0

    assert client.get(url, headers=headers, params={"kind": "os_update"}).json()["total"] == 1
    assert client.get(url, headers=headers, params={"search": "cam"}).json()["total"] == 2
    assert client.get(url, headers=headers, params={"search": "nothing"}).json()["total"] == 0
    # An exact name is one artifact per kind, not every name containing it.
    _upload(client, org.id, headers, name="camera-old", version="0.1")
    exact = client.get(url, headers=headers, params={"kind": "os_update", "name": "Camera"}).json()
    assert [(item["latest"]["name"], item["device_count"]) for item in exact["items"]] == [("CAMERA", 3)]


def test_a_device_type_filter_counts_its_versions_and_says_how_many_a_delete_removes(
    client: TestClient, db_session: Session
) -> None:
    org, headers = _setup(client, db_session)
    pi = client.post(f"/api/v1/organizations/{org.id}/device-types", headers=headers, json={"name": "Pi 5"}).json()
    _upload(client, org.id, headers, version="1.0", device_type_id=pi["id"])
    _upload(client, org.id, headers, version="1.1")
    _upload(client, org.id, headers, version="1.2")
    url = f"/api/v1/organizations/{org.id}/artifacts/packages"

    (item,) = client.get(url, headers=headers, params={"device_type_id": pi["id"]}).json()["items"]
    # The table counts the Pi's version; deleting the artifact removes all three.
    assert (item["version_count"], item["all_version_count"]) == (1, 3)
    (item,) = client.get(url, headers=headers).json()["items"]
    assert (item["version_count"], item["all_version_count"]) == (3, 3)


def test_version_filter_is_a_substring_unless_exact(client: TestClient, db_session: Session) -> None:
    org, headers = _setup(client, db_session)
    for version in ("1.0", "1.0.1", "2.1.0"):
        _upload(client, org.id, headers, version=version)
    url = f"/api/v1/organizations/{org.id}/artifacts"
    params = {"kind": "os_update", "name": "camera", "version": "1.0"}

    def versions(**extra) -> list[str]:
        response = client.get(url, headers=headers, params={**params, **extra})
        assert response.status_code == 200, response.text
        return sorted(item["version"] for item in response.json()["items"])

    assert versions() == ["1.0", "1.0.1", "2.1.0"]
    assert versions(version_exact="true") == ["1.0"]


def test_versions_list_and_device_counts(client: TestClient, db_session: Session) -> None:
    org, headers = _setup(client, db_session)
    first = _upload(client, org.id, headers, version="1.0")
    _upload(client, org.id, headers, version="1.1")
    _upload(client, org.id, headers, name="camera-tools", version="1.0")
    _install(db_session, org.id, first["id"], devices=2)

    versions = client.get(
        f"/api/v1/organizations/{org.id}/artifacts",
        headers=headers,
        params={"kind": "os_update", "name": "Camera"},
    ).json()
    assert [item["version"] for item in versions["items"]] == ["1.1", "1.0"]
    assert [item["device_count"] for item in versions["items"]] == [0, 2]

    shown = client.get(f"/api/v1/organizations/{org.id}/artifacts/{first['id']}", headers=headers).json()
    assert shown["device_count"] == 2 and shown["deployment_count"] == 1


def test_packages_need_membership(client: TestClient, db_session: Session) -> None:
    org, _ = _setup(client, db_session)
    create_user(db_session, email="stranger@example.com")
    stranger = auth_header(client, "stranger@example.com")
    assert client.get(f"/api/v1/organizations/{org.id}/artifacts/packages", headers=stranger).status_code == 404


# ------------------------------------------------------------- new version
def test_new_version_reuses_content_and_copies_settings(
    client: TestClient, db_session: Session, object_storage: InMemoryObjectStorage
) -> None:
    org, headers = _setup(client, db_session)
    source = _upload(client, org.id, headers, description="first")

    created = client.post(
        f"/api/v1/organizations/{org.id}/artifacts/{source['id']}/versions",
        headers=headers,
        json={"version": "1.0.1", "description": "same file"},
    )
    assert created.status_code == 201, created.text
    version = created.json()
    assert version["id"] != source["id"]
    assert version["name"] == "camera" and version["kind"] == "os_update"
    assert version["spec"] == source["spec"]
    assert version["checksum_sha256"] == source["checksum_sha256"]
    assert version["description"] == "same file"
    assert len(object_storage.objects) == 1
    row = db_session.get(Artifact, version["id"])
    assert row is not None and row.storage_key == db_session.get(Artifact, source["id"]).storage_key

    download = client.get(f"/api/v1/organizations/{org.id}/artifacts/{version['id']}/download", headers=headers)
    assert download.status_code == 200 and download.content == UPDATE

    event = db_session.query(AuditEvent).filter_by(action="artifact.version_create").one()
    assert event.metadata_["from_version"] == "1.0"


def test_new_version_with_changed_or_cleared_spec(client: TestClient, db_session: Session) -> None:
    org, headers = _setup(client, db_session)
    source = _upload(client, org.id, headers)
    url = f"/api/v1/organizations/{org.id}/artifacts/{source['id']}/versions"

    # The name stays: it is the one inside the file.
    spec = {"artifact_name": "camera-1", "commit_timeout_seconds": 900}
    changed = client.post(url, headers=headers, json={"version": "1.1", "spec": spec})
    assert changed.status_code == 201, changed.text
    assert changed.json()["spec"] == {**source["spec"], **spec}

    cleared = client.post(url, headers=headers, json={"version": "1.2", "spec": None})
    assert cleared.status_code == 201, cleared.text
    assert cleared.json()["spec"] is None

    invalid = client.post(url, headers=headers, json={"version": "1.3", "spec": {"container_name": "web"}})
    assert invalid.status_code == 422
    assert invalid.json()["error"]["code"] == "invalid_artifact_spec"


def test_new_version_refuses_an_existing_version(client: TestClient, db_session: Session) -> None:
    org, headers = _setup(client, db_session)
    source = _upload(client, org.id, headers)
    url = f"/api/v1/organizations/{org.id}/artifacts/{source['id']}/versions"
    assert client.post(url, headers=headers, json={"version": "1.0"}).status_code == 409
    assert client.post(url, headers=headers, json={"version": "bad version"}).status_code == 422


def test_new_version_of_an_image_artifact(client: TestClient, db_session: Session) -> None:
    from tests.test_artifact_kinds import DIGEST, _image_artifact

    org, headers = _setup(client, db_session)
    image = _image_artifact(org.id)
    db_session.add(image)
    db_session.commit()

    created = client.post(
        f"/api/v1/organizations/{org.id}/artifacts/{image.id}/versions",
        headers=headers,
        json={"version": "1.4-p8081", "spec": {"container_name": "web", "ports": ["8081:80"]}},
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["source"] == "registry_image" and body["image_digest"] == DIGEST
    assert body["spec"]["ports"] == ["8081:80"]


def test_shared_content_is_deleted_with_its_last_version(
    client: TestClient, db_session: Session, object_storage: InMemoryObjectStorage
) -> None:
    org, headers = _setup(client, db_session)
    source = _upload(client, org.id, headers)
    version = client.post(
        f"/api/v1/organizations/{org.id}/artifacts/{source['id']}/versions",
        headers=headers,
        json={"version": "1.1"},
    ).json()

    assert client.delete(f"/api/v1/organizations/{org.id}/artifacts/{source['id']}", headers=headers).status_code == 204
    assert len(object_storage.objects) == 1
    download = client.get(f"/api/v1/organizations/{org.id}/artifacts/{version['id']}/download", headers=headers)
    assert download.status_code == 200

    base = f"/api/v1/organizations/{org.id}/artifacts"
    assert client.delete(f"{base}/{version['id']}", headers=headers).status_code == 204
    assert object_storage.objects == {}


def test_new_version_needs_create_permission(client: TestClient, db_session: Session) -> None:
    org, headers = _setup(client, db_session)
    source = _upload(client, org.id, headers)
    viewer = create_user(db_session, email="viewer@example.com")
    add_member(db_session, org, viewer, OrganizationRole.VIEWER)
    response = client.post(
        f"/api/v1/organizations/{org.id}/artifacts/{source['id']}/versions",
        headers=auth_header(client, "viewer@example.com"),
        json={"version": "1.1"},
    )
    assert response.status_code == 403


def test_list_refuses_the_removed_type_filter(client: TestClient, db_session: Session) -> None:
    org, headers = _setup(client, db_session)
    response = client.get(f"/api/v1/organizations/{org.id}/artifacts", headers=headers, params={"type": "os_image"})
    assert response.status_code == 422
    assert "type was renamed to kind" in response.text
