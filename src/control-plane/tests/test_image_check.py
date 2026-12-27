"""Checks of the images of an app being made: found, right CPU, ports and data folders."""

from __future__ import annotations

import json
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.artifacts import image_digest
from app.artifacts.dependencies import get_artifact_service
from app.artifacts.image_check import ImageFacts, architecture, check_image
from app.devices.models import DeviceType
from app.registry.models import ContainerImage
from app.tenancy.models import OrganizationRole
from tests.conftest import add_member, auth_header, create_user
from tests.test_registry import HOST
from tests.test_stacks import _setup, fake_registry, stacks  # noqa: F401 (fixtures)

HUB = "https://registry-1.docker.io/v2/library/postgres"
INDEX = {
    "manifests": [
        {"digest": "sha256:amd", "platform": {"os": "linux", "architecture": "amd64"}},
        {"digest": "sha256:arm", "platform": {"os": "linux", "architecture": "arm", "variant": "v7"}},
        {"digest": "sha256:att", "platform": {"os": "unknown", "architecture": "unknown"}},
    ]
}
CONFIG = {
    "architecture": "amd64",
    "os": "linux",
    "config": {"ExposedPorts": {"5432/tcp": {}}, "Volumes": {"/var/lib/postgresql/data": {}}},
}


@pytest.fixture
def registry(monkeypatch: pytest.MonkeyPatch) -> dict[str, tuple[int, dict[str, str], Any]]:
    """Answers by address; anything else is 404. Requests to the registry need the token."""
    answers: dict[str, tuple[int, dict[str, str], Any]] = {
        f"{HUB}/manifests/17": (200, {}, INDEX),
        f"{HUB}/manifests/sha256:amd": (200, {}, {"config": {"digest": "sha256:cfg"}}),
        f"{HUB}/blobs/sha256:cfg": (307, {"location": "https://cdn.example.com/cfg"}, {}),
        "https://cdn.example.com/cfg": (200, {}, CONFIG),
    }

    def request(url: str, *, method: str, headers: dict[str, str], limit: int = 0):  # noqa: ANN202
        if url.startswith("https://auth.docker.io/token"):
            return 200, {}, b'{"token": "anon"}'
        if url.startswith("https://cdn."):
            assert "Authorization" not in headers
        elif headers.get("Authorization") != "Bearer anon":
            return 401, {"www-authenticate": 'Bearer realm="https://auth.docker.io/token",service="hub"'}, b""
        status, found, body = answers.get(url, (404, {}, {}))
        return status, found, body if isinstance(body, bytes) else json.dumps(body).encode()

    monkeypatch.setattr(image_digest, "_request", request)
    return answers


@pytest.mark.usefixtures("registry")
def test_a_public_image_tells_its_cpus_ports_and_data_folders() -> None:
    facts = check_image("postgres:17")
    assert facts == ImageFacts(
        "ok", architectures=["amd64", "arm"], ports=["5432/tcp"], volumes=["/var/lib/postgresql/data"]
    )


def test_an_image_for_one_cpu_has_no_platform_list(registry: dict[str, Any]) -> None:
    registry[f"{HUB}/manifests/17"] = (200, {}, {"config": {"digest": "sha256:cfg"}})
    assert check_image("postgres:17").architectures == ["amd64"]


@pytest.mark.parametrize(
    ("answer", "status", "message"),
    [
        ((404, {}, {}), "missing", "postgres:17 was not found"),
        ((401, {}, {}), "unknown", "does not exist, or it is private"),
        ((500, {}, {}), "unknown", "HTTP 500"),
        ((200, {}, b"<html>"), "unknown", "could not be read"),
        ((200, {}, []), "unknown", "could not be read"),
        ((200, {}, {"manifests": [{"platform": {"os": "linux"}}]}), "unknown", "could not be read"),
    ],
)
def test_what_is_wrong_is_said_not_raised(
    registry: dict[str, Any], answer: tuple[int, dict[str, str], Any], status: str, message: str
) -> None:
    registry[f"{HUB}/manifests/17"] = answer
    facts = check_image("postgres:17")
    assert facts.status == status and message in (facts.message or "")


def test_a_reference_that_does_not_parse_and_a_private_host() -> None:
    assert check_image("NOT AN IMAGE").status == "missing"
    assert check_image("127.0.0.1:5000/app:1").status == "unknown"


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("aarch64", "arm64"), ("x86_64", "amd64"),
        ("armv7l", "arm"), ("arm64", "arm64"),
        ("riscv64", "riscv64"), ("", None),
    ],
)
def test_cpu_names_of_devices_and_images_compare(name: str, expected: str | None) -> None:
    assert architecture(name) == expected


@pytest.mark.usefixtures("stacks")
def test_the_api_compares_with_the_devices_and_knows_the_own_registry(client: TestClient, db_session: Session) -> None:
    org, headers = _setup(client, db_session)
    pi = DeviceType(organization_id=org.id, name="Pi", slug="pi", architecture="aarch64")
    db_session.add_all(
        [
            pi,
            ContainerImage(
                organization_id=org.id,
                repository="web",
                tag="1.0",
                digest="sha256:" + "a" * 64,
                media_type="x",
                size_bytes=1,
                platforms=[{"os": "linux", "architecture": "amd64"}],
                pushed_at=org.created_at,
            ),
        ]
    )
    db_session.commit()
    build = client.app.dependency_overrides[get_artifact_service]
    asked: list[list[str]] = []

    def service():  # noqa: ANN202
        made = build()

        def look_up(images: list[str]) -> dict[str, ImageFacts]:
            asked.append(images)
            return {image: ImageFacts("ok", architectures=["amd64", "arm64"]) for image in images}

        made.look_up_images = look_up
        return made

    client.app.dependency_overrides[get_artifact_service] = service
    url = f"/api/v1/organizations/{org.id}/artifacts/images/check"
    images = ["nginx:1.27", f"{HOST}/acme/web:1.0", f"{HOST}/acme/web:2.0", f"{HOST}/other/web:1.0", "${IMAGE}"]
    body = {"images": images, "device_type_ids": [str(pi.id)]}
    response = client.post(url, headers=headers, json=body)
    assert response.status_code == 200, response.text
    assert [(item["status"], item["missing_architectures"]) for item in response.json()] == [
        ("ok", []),
        ("ok", ["arm64"]),
        ("missing", []),
        ("unknown", []),
        ("unknown", []),
    ]
    assert asked == [["nginx:1.27"]]

    viewer = create_user(db_session, email="viewer@example.com")
    add_member(db_session, org, viewer, OrganizationRole.VIEWER)
    assert client.post(url, headers=auth_header(client, "viewer@example.com"), json=body).status_code == 403


@pytest.mark.usefixtures("stacks")
def test_a_container_app_is_saved_with_its_settings(client: TestClient, db_session: Session) -> None:
    org, headers = _setup(client, db_session)
    base = f"/api/v1/organizations/{org.id}/artifacts"
    page = {"settings": [{"name": "TOKEN", "label": "Token", "type": "password", "required": True}]}
    made = client.post(f"{base}/images", headers=headers, json={"image": "nginx:1.27", "page": page})
    assert made.status_code == 201, made.text
    stored = client.get(f"{base}/{made.json()['id']}/page", headers=headers).json()
    assert stored["settings"][0]["label"] == "Token"
    readable = {"container_name": "web", "env": {"TOKEN": "x"}}
    refused = client.post(
        f"{base}/images", headers=headers, json={"image": "nginx:1.28", "page": page, "spec": readable}
    )
    assert refused.status_code == 422 and refused.json()["error"]["code"] == "invalid_app_page"
