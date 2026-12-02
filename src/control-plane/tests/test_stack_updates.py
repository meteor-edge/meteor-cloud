"""Stack update offers: newer images pushed for a stack's services."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.registry.models import ContainerImage
from app.tenancy.models import OrganizationRole
from tests.conftest import add_member, auth_header, create_user
from tests.test_registry import HOST
from tests.test_registry_catalog import FakeRegistry
from tests.test_stacks import CAMERA, _save, _setup, fake_registry, stacks  # noqa: F401  (fixtures)

A, C, D = "sha256:" + "a" * 64, "sha256:" + "c" * 64, "sha256:" + "d" * 64
T0 = datetime(2026, 12, 1, 12, tzinfo=UTC)


def _image(db_session: Session, org, repository: str, tag: str, digest: str, pushed_at: datetime) -> None:
    db_session.add(
        ContainerImage(
            organization_id=org.id,
            repository=repository,
            tag=tag,
            digest=digest,
            media_type="application/vnd.oci.image.manifest.v1+json",
            size_bytes=1,
            platforms=[],
            pushed_at=pushed_at,
        )
    )
    db_session.commit()


def test_newer_pushes_are_offered(
    client: TestClient,
    db_session: Session,
    stacks: list[str],  # noqa: F811
    fake_registry: FakeRegistry,  # noqa: F811
) -> None:
    org, headers = _setup(client, db_session)
    fake_registry.push("acme/camera-app", "1.4")  # digest A
    artifact = _save(client, org.id, headers).json()["artifact"]
    url = f"/api/v1/organizations/{org.id}/artifacts/{artifact['id']}/stack-updates"
    _image(db_session, org, "camera-app", "1.4", A, T0)
    assert client.get(url, headers=headers).json() == []

    _image(db_session, org, "camera-app", "1.3", C, T0 - timedelta(days=1))  # older: no offer
    _image(db_session, org, "camera-app", "meteorcloud-pin-" + "d" * 64, D, T0 + timedelta(days=2))  # hidden
    _image(db_session, org, "other", "9", D, T0 + timedelta(days=2))  # another repository
    assert client.get(url, headers=headers).json() == []

    _image(db_session, org, "camera-app", "1.5", D, T0 + timedelta(hours=1))
    offers = client.get(url, headers=headers).json()
    assert len(offers) == 1
    offer = offers[0]
    assert offer["service"] == "camera-app"
    assert offer["current_image"] == f"{HOST}/acme/camera-app:1.4" and offer["current_digest"] == A
    assert offer["image"] == f"{HOST}/acme/camera-app:1.5" and offer["digest"] == D
    assert offer["tag_moved"] is False

    # Taking the offer: the next version pins the offered digest.
    services = [
        {**CAMERA["services"][0], "image": offer["image"], "image_digest": offer["digest"]},
        CAMERA["services"][1],
    ]
    fake_registry.push("acme/camera-app", "1.5", seed="d")
    fake_registry.images["acme/camera-app"][D] = D  # the fake resolves a digest reference too
    saved = _save(client, org.id, headers, services=services)
    assert saved.status_code == 201, saved.text
    newer = saved.json()["artifact"]
    assert newer["version"] == "2"
    url2 = f"/api/v1/organizations/{org.id}/artifacts/{newer['id']}/stack-updates"
    assert client.get(url2, headers=headers).json() == []


def test_a_moved_tag_is_offered(
    client: TestClient,
    db_session: Session,
    stacks: list[str],  # noqa: F811
    fake_registry: FakeRegistry,  # noqa: F811
) -> None:
    org, headers = _setup(client, db_session)
    fake_registry.push("acme/camera-app", "1.4")
    artifact = _save(client, org.id, headers).json()["artifact"]
    # The registry only keeps the newest digest of 1.4 (the old one is no longer listed).
    _image(db_session, org, "camera-app", "1.4", D, T0)
    offers = client.get(
        f"/api/v1/organizations/{org.id}/artifacts/{artifact['id']}/stack-updates", headers=headers
    ).json()
    assert [(o["image"], o["tag_moved"]) for o in offers] == [(f"{HOST}/acme/camera-app:1.4", True)]


def test_without_a_row_for_the_pinned_image_older_tags_are_not_offered(
    client: TestClient,
    db_session: Session,
    stacks: list[str],  # noqa: F811
    fake_registry: FakeRegistry,  # noqa: F811
) -> None:
    org, headers = _setup(client, db_session)
    fake_registry.push("acme/camera-app", "1.4")
    artifact = _save(client, org.id, headers).json()["artifact"]
    url = f"/api/v1/organizations/{org.id}/artifacts/{artifact['id']}/stack-updates"
    # The pinned digest has no listed row; 1.3 was pushed before this stack version was saved.
    _image(db_session, org, "camera-app", "1.3", C, datetime.now(UTC) - timedelta(days=3))
    assert client.get(url, headers=headers).json() == []
    _image(db_session, org, "camera-app", "1.5", D, datetime.now(UTC) + timedelta(hours=1))
    assert [o["image"] for o in client.get(url, headers=headers).json()] == [f"{HOST}/acme/camera-app:1.5"]


def test_no_offers_for_other_artifacts_and_outsiders(
    client: TestClient,
    db_session: Session,
    stacks: list[str],  # noqa: F811
    fake_registry: FakeRegistry,  # noqa: F811
) -> None:
    org, headers = _setup(client, db_session)
    fake_registry.push("acme/camera-app", "1.4")
    artifact = _save(client, org.id, headers).json()["artifact"]
    _image(db_session, org, "camera-app", "1.5", D, datetime.now(UTC) + timedelta(hours=1))
    url = f"/api/v1/organizations/{org.id}/artifacts/{artifact['id']}/stack-updates"
    add_member(db_session, org, create_user(db_session, email="v@example.com"), OrganizationRole.VIEWER)
    assert len(client.get(url, headers=auth_header(client, "v@example.com")).json()) == 1
    create_user(db_session, email="out@example.com")
    assert client.get(url, headers=auth_header(client, "out@example.com")).status_code == 404
