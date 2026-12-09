"""Artifacts carry their kind, source and install spec (issue #165, phase 1)."""

from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.artifacts.kinds import ArtifactKind, ArtifactSource, validate_artifact_spec
from app.artifacts.models import Artifact
from app.core.exceptions import ValidationAppError
from app.deployments.kinds import WorkloadKind, validate_workload_spec
from tests.conftest import auth_header, create_org_with_owner, create_user
from tests.storage import InMemoryObjectStorage

UNIT = b"[Service]\nExecStart=/usr/bin/camera\n"
DIGEST = "sha256:" + "a" * 64


# ------------------------------------------------------------------ validation
def test_spec_is_validated_and_normalized_like_a_deploy_spec() -> None:
    spec = {"container_name": " web ", "image": "web:1.0", "ports": ["8080:80"]}
    assert validate_artifact_spec(ArtifactKind.DOCKER, spec) == validate_workload_spec(WorkloadKind.DOCKER, spec)
    assert validate_artifact_spec(ArtifactKind.SYSTEMD, {"unit_name": "cam.service"}) == {
        "unit_name": "cam.service",
        "start": True,
    }


def test_spec_is_optional() -> None:
    assert validate_artifact_spec(ArtifactKind.DOCKER, None) is None
    assert validate_artifact_spec(ArtifactKind.OS_IMAGE, None) is None
    assert validate_artifact_spec(ArtifactKind.OS_IMAGE, {}) is None


@pytest.mark.parametrize(
    ("kind", "spec"),
    [
        (ArtifactKind.SYSTEMD, {}),
        (ArtifactKind.DOCKER_COMPOSE, {"project_name": ""}),
        (ArtifactKind.DOCKER, {"container_name": "web", "volumes": ["/etc:/etc"]}),
        # Kinds without an install spec.
        (ArtifactKind.OS_IMAGE, {"unit_name": "x.service"}),
        # Where an image is lives on the artifact (source), not in its spec.
        (ArtifactKind.DOCKER, {"container_name": "web", "registry": "meteorcloud", "image": "web:1"}),
        (ArtifactKind.DOCKER, {"container_name": "web", "image": "web:1", "image_digest": DIGEST}),
    ],
)
def test_invalid_specs_are_refused(kind: ArtifactKind, spec: dict) -> None:
    with pytest.raises(ValidationAppError) as exc:
        validate_artifact_spec(kind, spec)
    assert exc.value.code == "invalid_artifact_spec"


# ------------------------------------------------------------------------- API
def _setup(client: TestClient, db_session: Session):
    owner = create_user(db_session, email="owner@example.com")
    org, _ = create_org_with_owner(db_session, owner)
    return org, auth_header(client, "owner@example.com")


def _upload(client: TestClient, org_id, headers, **fields):
    data = {"name": "camera", "version": "1.0", "kind": "systemd", **fields}
    return client.post(
        f"/api/v1/organizations/{org_id}/artifacts",
        headers=headers,
        data=data,
        files={"file": ("camera.service", UNIT, "text/plain")},
    )


def _stack(client: TestClient, org_id, headers, **fields):
    body = {"name": "stack", "version": "1.0", "services": [{"name": "web", "image": "nginx:alpine"}], **fields}
    return client.post(f"/api/v1/organizations/{org_id}/artifacts/stacks", headers=headers, json=body)


def test_upload_with_spec(client: TestClient, db_session: Session) -> None:
    org, headers = _setup(client, db_session)

    uploaded = _upload(
        client,
        org.id,
        headers,
        spec='{"unit_name": " camera.service ", "health_check": {"timeout_seconds": 30}}',
    )
    assert uploaded.status_code == 201, uploaded.text
    artifact = uploaded.json()
    assert artifact["kind"] == "systemd"
    assert artifact["source"] == "file"
    assert artifact["spec"] == {
        "unit_name": "camera.service",
        "start": True,
        "health_check": {"timeout_seconds": 30, "stable_seconds": 10, "http_url": None, "rollback": True},
    }
    assert artifact["image_ref"] is None and artifact["image_digest"] is None
    assert artifact["platforms"] == []

    fetched = client.get(f"/api/v1/organizations/{org.id}/artifacts/{artifact['id']}", headers=headers).json()
    assert fetched["spec"] == artifact["spec"]


def test_upload_without_spec(client: TestClient, db_session: Session) -> None:
    org, headers = _setup(client, db_session)
    uploaded = _upload(client, org.id, headers)
    assert uploaded.status_code == 201, uploaded.text
    # Nobody has to give the unit name: it is the file's.
    assert uploaded.json()["spec"] == {"unit_name": "camera.service", "start": True}


def test_upload_refuses_a_spec_that_does_not_fit_the_kind(
    client: TestClient, db_session: Session, object_storage: InMemoryObjectStorage
) -> None:
    org, headers = _setup(client, db_session)

    wrong = _upload(client, org.id, headers, spec='{"start": "maybe"}')
    assert wrong.status_code == 422
    assert wrong.json()["error"]["code"] == "invalid_artifact_spec"

    on_os_image = _upload(client, org.id, headers, kind="os_image", spec='{"unit_name": "x.service"}')
    assert on_os_image.status_code == 422
    assert on_os_image.json()["error"]["code"] == "invalid_artifact_spec"

    not_json = _upload(client, org.id, headers, spec="unit_name=x")
    assert not_json.status_code == 422
    not_object = _upload(client, org.id, headers, spec='["x"]')
    assert not_object.status_code == 422

    # The field from before kinds is refused, not ignored (that would upload an os_image).
    old_field = _upload(client, org.id, headers, type="systemd")
    assert old_field.status_code == 422

    # Refused before anything is stored.
    assert object_storage.objects == {}


def test_list_filters_by_kind_and_source(client: TestClient, db_session: Session) -> None:
    org, headers = _setup(client, db_session)
    assert _upload(client, org.id, headers).status_code == 201
    assert _stack(client, org.id, headers).status_code == 201
    url = f"/api/v1/organizations/{org.id}/artifacts"

    assert client.get(url, headers=headers, params={"kind": "systemd"}).json()["total"] == 1
    assert client.get(url, headers=headers, params={"source": "file"}).json()["total"] == 2
    assert client.get(url, headers=headers, params={"source": "registry_image"}).json()["total"] == 0
    assert client.get(url, headers=headers, params={"kind": "nope"}).status_code == 422
    # Kinds nothing installed were removed.
    for removed in ("firmware", "configuration", "other"):
        assert client.get(url, headers=headers, params={"kind": removed}).status_code == 422
        assert _upload(client, org.id, headers, kind=removed, name="old").status_code == 422


def _image_artifact(org_id: uuid.UUID, **overrides) -> Artifact:
    fields = {
        "organization_id": org_id,
        "name": "web",
        "version": "1.4",
        "kind": ArtifactKind.DOCKER,
        "source": ArtifactSource.REGISTRY_IMAGE,
        "image_ref": "registry.example.com/acme/web:1.4",
        "image_digest": DIGEST,
        "size_bytes": 1234,
        "platforms": [{"os": "linux", "architecture": "arm64"}],
        "spec": {"container_name": "web", "ports": ["8080:80"]},
    }
    return Artifact(**{**fields, **overrides})


def test_image_artifact_has_no_file_to_download(client: TestClient, db_session: Session) -> None:
    org, headers = _setup(client, db_session)
    artifact = _image_artifact(org.id)
    db_session.add(artifact)
    db_session.commit()
    base = f"/api/v1/organizations/{org.id}/artifacts/{artifact.id}"

    shown = client.get(base, headers=headers).json()
    assert shown["source"] == "registry_image"
    assert shown["image_digest"] == DIGEST
    assert shown["file_name"] is None and shown["checksum_sha256"] is None
    assert shown["platforms"] == [{"os": "linux", "architecture": "arm64"}]

    download = client.get(f"{base}/download", headers=headers)
    assert download.status_code == 409
    assert download.json()["error"]["code"] == "artifact_has_no_file"
    link = client.post(f"{base}/download-link", headers=headers)
    assert link.status_code == 409

    # Deleting an image artifact touches no object storage.
    assert client.delete(base, headers=headers).status_code == 204


def test_only_workload_kinds_are_deployed(client: TestClient, db_session: Session) -> None:
    org, headers = _setup(client, db_session)
    os_image = client.post(
        f"/api/v1/organizations/{org.id}/artifacts",
        headers=headers,
        data={"name": "os", "version": "1.0", "kind": "os_image"},
        files={"file": ("os.img", b"x", "application/octet-stream")},
    ).json()
    response = client.post(
        f"/api/v1/organizations/{org.id}/deployments",
        headers=headers,
        json={"artifact_id": os_image["id"], "target": {"device_ids": [str(org.id)]}},
    )
    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "artifact_not_deployable"


@pytest.mark.parametrize(
    "overrides",
    [
        # A file artifact needs its file.
        {"source": ArtifactSource.FILE},
        # An image needs its reference, and no file.
        {"image_ref": None},
        {"storage_key": "organizations/x/artifacts/y/z"},
        # Only containers come from an image.
        {"kind": ArtifactKind.SYSTEMD},
        # Our own registry always tells us the digest.
        {"image_digest": None},
        # Only OS images are published.
        {"published": True},
    ],
)
def test_database_refuses_inconsistent_sources(client: TestClient, db_session: Session, overrides: dict) -> None:
    org, _ = _setup(client, db_session)
    db_session.add(_image_artifact(org.id, **overrides))
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()


def test_external_image_may_be_unpinned(client: TestClient, db_session: Session) -> None:
    org, _ = _setup(client, db_session)
    db_session.add(_image_artifact(org.id, source=ArtifactSource.EXTERNAL_IMAGE, image_digest=None))
    db_session.commit()
