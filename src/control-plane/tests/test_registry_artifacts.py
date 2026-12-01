"""Registry pushes create artifact versions (issue #165, PR B)."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.artifacts.kinds import ArtifactKind, ArtifactSource
from app.artifacts.models import Artifact
from app.registry.catalog import CatalogService, pin_tag
from app.registry.models import ContainerImage
from tests.storage import InMemoryObjectStorage
from tests.test_registry import HOST, _token, registry, registry_settings  # noqa: F401
from tests.test_registry_catalog import FakeRegistry, _claim, _event, _notify, fake  # noqa: F401

A, B = "sha256:" + "a" * 64, "sha256:" + "b" * 64


@pytest.fixture(autouse=True)
def _no_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.registry.catalog.time.sleep", lambda _: None)


def _artifacts(session: Session) -> list[Artifact]:
    session.expire_all()
    return list(session.scalars(select(Artifact).order_by(Artifact.created_at, Artifact.version)))


def test_a_push_creates_an_artifact_version(registry: TestClient, db_session: Session, fake: FakeRegistry) -> None:  # noqa: F811
    org, headers, _ = _claim(registry, db_session)
    token = _token(registry, org, headers, name="ci")
    fake.push("acme/team/web", "1.4")
    assert _notify(registry, _event("push", "acme/team/web", "1.4", token["id"])).status_code == 204

    (artifact,) = _artifacts(db_session)
    assert (artifact.name, artifact.version, artifact.kind, artifact.source) == (
        "team/web",
        "1.4",
        ArtifactKind.DOCKER,
        ArtifactSource.REGISTRY_IMAGE,
    )
    assert artifact.image_ref == f"{HOST}/acme/team/web:1.4"
    assert artifact.image_digest == A
    assert artifact.size_bytes == 7 and artifact.platforms[0]["architecture"] == "arm64"
    assert artifact.storage_key is None and artifact.spec is None and artifact.tag_moved_at is None
    assert artifact.metadata_ == {"pushed_by_token_id": token["id"]}
    # The token belongs to the owner (a personal token): the push counts as theirs.
    assert artifact.created_by_user_id is not None

    # The same push announced again changes nothing.
    _notify(registry, _event("push", "acme/team/web", "1.4"))
    assert len(_artifacts(db_session)) == 1

    listed = registry.get(
        f"/api/v1/organizations/{org.id}/artifacts", headers=headers, params={"source": "registry_image"}
    ).json()
    assert listed["total"] == 1 and listed["items"][0]["image_digest"] == A


def test_a_moved_tag_is_a_new_version_and_the_old_one_is_kept(
    registry: TestClient,  # noqa: F811
    db_session: Session,
    fake: FakeRegistry,  # noqa: F811
) -> None:
    org, headers, _ = _claim(registry, db_session)
    fake.push("acme/web", "1.4")
    _notify(registry, _event("push", "acme/web", "1.4"))
    fake.push("acme/web", "1.4", "b")
    _notify(registry, _event("push", "acme/web", "1.4"))

    old, new = _artifacts(db_session)
    assert (old.image_digest, new.image_digest) == (A, B)
    assert old.tag_moved_at is not None and new.tag_moved_at is None
    # The old content stays in the registry while its version exists.
    assert fake.images["acme/web"][pin_tag(A)] == A

    shown = registry.get(f"/api/v1/organizations/{org.id}/artifacts/{old.id}", headers=headers).json()
    assert shown["tag_moved_at"] is not None

    # Moved back: the older row is current again; no third row.
    fake.push("acme/web", "1.4")
    _notify(registry, _event("push", "acme/web", "1.4"))
    old, new = _artifacts(db_session)
    assert old.tag_moved_at is None and new.tag_moved_at is not None


def test_tags_that_are_no_version_get_no_artifact(
    registry: TestClient,  # noqa: F811
    db_session: Session,
    fake: FakeRegistry,  # noqa: F811
) -> None:
    _claim(registry, db_session)
    fake.push("acme/web", "_build")
    fake.push("acme/web", "x" * 70)
    _notify(registry, _event("push", "acme/web", "_build"), _event("push", "acme/web", "x" * 70))
    assert _artifacts(db_session) == []
    # Still listed as images, and not retried on every comparison.
    images = db_session.scalars(select(ContainerImage)).all()
    assert len(images) == 2 and all(image.artifact_digest == image.digest for image in images)


def test_reconcile_creates_missing_artifacts_once(
    registry: TestClient,  # noqa: F811
    db_session: Session,
    fake: FakeRegistry,  # noqa: F811
) -> None:
    org, headers, _ = _claim(registry, db_session)
    fake.push("acme/web", "1.0")
    fake.push("acme/web", "1.1", "b")
    catalog = CatalogService(db_session, registry_settings(), fake)
    catalog.reconcile()
    assert len(_artifacts(db_session)) == 2

    # Images stored before pushes made artifacts.
    db_session.execute(update(ContainerImage).values(artifact_digest=None))
    for artifact in _artifacts(db_session):
        db_session.delete(artifact)
    db_session.commit()
    catalog.reconcile()
    assert sorted(a.version for a in _artifacts(db_session)) == ["1.0", "1.1"]

    # A version someone deleted does not come back while its tag stays the same.
    (first, _) = _artifacts(db_session)
    assert registry.delete(f"/api/v1/organizations/{org.id}/artifacts/{first.id}", headers=headers).status_code == 204
    catalog.reconcile()
    assert [a.version for a in _artifacts(db_session)] == ["1.1"]


def test_reconcile_makes_no_artifact_for_a_tag_gone_from_the_registry(
    registry: TestClient,  # noqa: F811
    db_session: Session,
    fake: FakeRegistry,  # noqa: F811
) -> None:
    _claim(registry, db_session)
    fake.push("acme/web", "1.0")
    fake.push("acme/web", "1.1", "b")
    catalog = CatalogService(db_session, registry_settings(), fake)
    catalog.reconcile()
    # Rows from before pushes made artifacts, and tag 1.0 deleted with the event missed.
    db_session.execute(update(ContainerImage).values(artifact_digest=None))
    for artifact in _artifacts(db_session):
        db_session.delete(artifact)
    db_session.commit()
    fake.delete_tag("acme/web", "1.0")

    catalog.reconcile()
    assert [a.version for a in _artifacts(db_session)] == ["1.1"]
    db_session.expire_all()
    assert [image.tag for image in db_session.scalars(select(ContainerImage))] == ["1.1"]


def test_a_version_made_from_a_registry_version_is_not_moved_by_pushes(
    registry: TestClient,  # noqa: F811
    db_session: Session,
    fake: FakeRegistry,  # noqa: F811
) -> None:
    org, headers, _ = _claim(registry, db_session)
    fake.push("acme/web", "1.4")
    _notify(registry, _event("push", "acme/web", "1.4"))
    (pushed,) = _artifacts(db_session)
    made = registry.post(
        f"/api/v1/organizations/{org.id}/artifacts/{pushed.id}/versions",
        headers=headers,
        json={"version": "1.5", "spec": {"container_name": "web"}},
    )
    assert made.status_code == 201, made.text
    # A later push of tag 1.5 is that tag's own version; the user's 1.5 stays as it is.
    fake.push("acme/web", "1.5", "b")
    _notify(registry, _event("push", "acme/web", "1.5"))
    copy = next(a for a in _artifacts(db_session) if str(a.id) == made.json()["id"])
    assert copy.tag_moved_at is None and copy.image_digest == A
    assert copy.metadata_["copied_from"] == str(pushed.id)
    pushed_15 = [a for a in _artifacts(db_session) if a.version == "1.5" and a.id != copy.id]
    assert [a.image_digest for a in pushed_15] == [B]


def test_registry_cleanup_keeps_what_artifacts_use(
    registry: TestClient,  # noqa: F811
    db_session: Session,
    fake: FakeRegistry,  # noqa: F811
) -> None:
    org, headers, base = _claim(registry, db_session)
    fake.push("acme/web", "1.0")
    _notify(registry, _event("push", "acme/web", "1.0"))
    (artifact,) = _artifacts(db_session)

    # Deleting the tag from the Images page keeps the content for the artifact version.
    assert registry.delete(base, headers=headers, params={"repository": "web", "tag": "1.0"}).status_code == 204
    assert fake.images["acme/web"] == {pin_tag(A): A}
    assert _artifacts(db_session)[0].id == artifact.id

    catalog = CatalogService(db_session, registry_settings(), fake)
    catalog.reconcile()
    assert pin_tag(A) in fake.images["acme/web"]

    # Without the artifact, the next comparison lets garbage collection free it.
    registry.delete(f"/api/v1/organizations/{org.id}/artifacts/{artifact.id}", headers=headers)
    catalog.reconcile()
    assert pin_tag(A) not in fake.images["acme/web"]


def test_artifacts_stay_in_their_organization(
    registry: TestClient,  # noqa: F811
    db_session: Session,
    fake: FakeRegistry,  # noqa: F811
) -> None:
    acme, _, _ = _claim(registry, db_session)
    other, other_headers, _ = _claim(registry, db_session, slug="other", email="other@example.com")
    fake.push("acme/web", "1.0")
    fake.push("other/web", "1.0", "b")
    _notify(registry, _event("push", "acme/web", "1.0"), _event("push", "other/web", "1.0"))
    by_org = {a.organization_id: a.image_digest for a in _artifacts(db_session)}
    assert by_org == {acme.id: A, other.id: B}
    listed = registry.get(f"/api/v1/organizations/{other.id}/artifacts", headers=other_headers).json()
    assert [item["image_ref"] for item in listed["items"]] == [f"{HOST}/other/web:1.0"]


# ------------------------------------------------------------ external images
@pytest.fixture
def resolved(client: TestClient, db_session: Session, object_storage: InMemoryObjectStorage) -> list[str]:
    """Images the fake resolver was asked about; it answers with digest B, or fails for 'private/'."""
    from app.artifacts.dependencies import get_artifact_service
    from app.artifacts.image_digest import DigestResolutionError
    from app.artifacts.service import ArtifactService

    asked: list[str] = []

    def resolve(image: str) -> str:
        asked.append(image)
        if image.startswith("ghcr.io/private/"):
            raise DigestResolutionError("needs a login")
        return B

    def service() -> ArtifactService:
        built = ArtifactService(
            db_session, object_storage, settings=registry_settings(release_resolve_image_digests=True)
        )
        built.resolve_digest = resolve
        return built

    client.app.dependency_overrides[get_artifact_service] = service
    return asked


def _external(client: TestClient, org_id, headers, **body):
    return client.post(f"/api/v1/organizations/{org_id}/artifacts/images", headers=headers, json=body)


def test_external_image_is_pinned_by_digest(client: TestClient, db_session: Session, resolved: list[str]) -> None:
    from tests.test_registry import _setup

    org, headers = _setup(client, db_session)
    created = _external(client, org.id, headers, image="nginx:1.27", spec={"container_name": "web"})
    assert created.status_code == 201, created.text
    body = created.json()
    assert (body["name"], body["version"], body["kind"], body["source"]) == (
        "nginx",
        "1.27",
        "docker",
        "external_image",
    )
    assert (body["image_ref"], body["image_digest"]) == ("nginx:1.27", B)
    assert body["spec"]["container_name"] == "web" and body["file_name"] is None
    assert resolved == ["nginx:1.27"]

    # A digest in the reference is used as it is; name and version can be chosen.
    pinned = _external(client, org.id, headers, image=f"ghcr.io/acme/api@{A}", name="api", version="2.0").json()
    assert (pinned["image_ref"], pinned["image_digest"], pinned["version"]) == ("ghcr.io/acme/api:latest", A, "2.0")
    assert resolved == ["nginx:1.27"]

    # Same name and version again is refused, like an upload.
    assert _external(client, org.id, headers, image="nginx:1.27").status_code == 409


def test_external_image_that_cannot_be_resolved_keeps_its_tag(
    client: TestClient, db_session: Session, resolved: list[str]
) -> None:
    from tests.test_registry import _setup

    org, headers = _setup(client, db_session)
    created = _external(client, org.id, headers, image="ghcr.io/private/app:3")
    assert created.status_code == 201, created.text
    assert created.json()["image_digest"] is None


@pytest.mark.parametrize(
    ("body", "code"),
    [
        ({"image": f"{HOST}/acme/web:1.0"}, "use_registry_push"),
        ({"image": "NOT AN IMAGE"}, "invalid_image_reference"),
        ({"image": "nginx:1.27", "spec": {"unit_name": "x.service"}}, "invalid_artifact_spec"),
    ],
)
def test_external_image_refusals(
    client: TestClient, db_session: Session, resolved: list[str], body: dict, code: str
) -> None:
    from tests.test_registry import _setup

    org, headers = _setup(client, db_session)
    response = _external(client, org.id, headers, **body)
    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == code


def test_external_image_can_require_a_digest(client: TestClient, db_session: Session, resolved: list[str]) -> None:
    from app.artifacts.dependencies import get_artifact_service
    from tests.test_registry import _setup

    org, headers = _setup(client, db_session)
    build = client.app.dependency_overrides[get_artifact_service]

    def strict():
        service = build()
        service.settings = registry_settings(release_resolve_image_digests=True, release_require_image_digests=True)
        return service

    client.app.dependency_overrides[get_artifact_service] = strict
    refused = _external(client, org.id, headers, image="ghcr.io/private/app:3")
    assert refused.status_code == 422, refused.text
    assert refused.json()["error"]["code"] == "image_digest_unresolved"
