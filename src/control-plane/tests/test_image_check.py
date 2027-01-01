"""Checks of the images of an app being made: found, right CPU, ports and data folders."""

from __future__ import annotations

import json
import socket
import threading
import time
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.artifacts import image_check, image_digest
from app.artifacts.dependencies import get_artifact_service
from app.artifacts.image_check import ImageFacts, architecture, check_image, check_images, runs_on
from app.devices.models import DeviceType
from app.registry.models import ContainerImage
from app.tenancy.models import OrganizationRole
from tests.conftest import add_member, auth_header, create_user
from tests.test_registry import HOST
from tests.test_stacks import _setup, fake_registry, stacks  # noqa: F401 (fixtures)

HUB = "https://registry-1.docker.io/v2/library/postgres"
DIGEST = "sha256:" + "1" * 64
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
        f"{HUB}/manifests/{DIGEST}": (200, {}, INDEX),
        f"{HUB}/manifests/sha256:amd": (200, {}, {"config": {"digest": "sha256:cfg"}}),
        f"{HUB}/blobs/sha256:cfg": (307, {"location": "https://cdn.example.com/cfg"}, {}),
        "https://cdn.example.com/cfg": (200, {}, CONFIG),
    }

    asked: list[str] = []
    answers["asked"] = asked  # type: ignore[assignment]

    def request(url: str, *, method: str, headers: dict[str, str], limit: int = 0):  # noqa: ANN202
        asked.append(f"{method} {url}")
        if url.startswith("https://auth.docker.io/token"):
            return 200, {}, b'{"token": "anon"}'
        if url.startswith("https://cdn."):
            assert "Authorization" not in headers
        elif headers.get("Authorization") != "Bearer anon":
            return 401, {"www-authenticate": 'Bearer realm="https://auth.docker.io/token",service="hub"'}, b""
        status, found, body = answers.get(url, (404, {}, {}))
        if method == "HEAD":
            return status, {**found, **({"docker-content-digest": DIGEST} if status == 200 else {})}, b""
        return status, found, body if isinstance(body, bytes) else json.dumps(body).encode()

    monkeypatch.setattr(image_digest, "_request", request)
    monkeypatch.setattr(image_check, "_known", {})
    return answers


@pytest.mark.usefixtures("registry")
def test_a_public_image_tells_its_cpus_ports_and_data_folders() -> None:
    facts = check_image("postgres:17")
    assert facts == ImageFacts(
        "ok", architectures=["amd64", "arm/v7"], ports=["5432/tcp"], volumes=["/var/lib/postgresql/data"]
    )


def test_an_image_for_one_cpu_has_no_platform_list(registry: dict[str, Any]) -> None:
    registry[f"{HUB}/manifests/{DIGEST}"] = (200, {}, {"config": {"digest": "sha256:cfg"}})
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
    # The tag's digest is answered; what it points to is not. Without a digest the tag is read.
    registry[f"{HUB}/manifests/{DIGEST}"] = registry[f"{HUB}/manifests/17"] = answer
    facts = check_image("postgres:17")
    assert facts.status == status and message in (facts.message or "")


def test_the_same_image_is_read_once(registry: dict[str, Any]) -> None:
    first = check_image("postgres:17")
    registry["asked"].clear()  # type: ignore[attr-defined]
    assert check_image("postgres:17") == first
    # Only the tag's digest, which Docker Hub does not count as a pull.
    reads = [line for line in registry["asked"] if "/manifests/" in line or "/blobs/" in line]
    assert {line.split()[0] for line in reads} == {"HEAD"}


def test_older_arm_devices_need_an_older_build() -> None:
    assert runs_on("arm/v7", ["amd64", "arm/v6"]) and runs_on("arm/v7", ["arm/v7"])
    assert not runs_on("arm/v6", ["amd64", "arm/v7", "arm64"]) and not runs_on("arm64", ["arm/v7"])


def test_a_slow_registry_does_not_hold_up_the_others(monkeypatch: pytest.MonkeyPatch) -> None:
    release = threading.Event()

    def look_up(image: str) -> ImageFacts:
        if image == "slow:1":
            release.wait(10)
        return ImageFacts("ok")

    monkeypatch.setattr(image_check, "check_image", look_up)
    monkeypatch.setattr(image_check, "_CHECK_SECONDS", 0.3)
    found = check_images(["slow:1", "fast:1"])
    release.set()
    assert (found["slow:1"].status, found["fast:1"].status) == ("unknown", "ok")


def test_a_host_that_drips_its_answer_is_cut_off(monkeypatch: pytest.MonkeyPatch) -> None:
    server = socket.create_server(("127.0.0.1", 0))
    stop = threading.Event()

    def drip() -> None:
        connection, _ = server.accept()
        with connection:
            try:
                while not stop.wait(0.05):
                    connection.sendall(b"\x16")
            except OSError:
                pass

    thread = threading.Thread(target=drip, daemon=True)
    thread.start()
    monkeypatch.setattr(image_digest, "_require_public_host", lambda url: None)
    monkeypatch.setattr(image_digest, "_TOTAL_SECONDS", 0.5)
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    started = time.monotonic()
    with pytest.raises(image_digest.DigestResolutionError, match="unreachable"):
        image_digest._request(f"https://127.0.0.1:{server.getsockname()[1]}/v2/", method="GET", headers={})
    assert time.monotonic() - started < 4
    stop.set()
    server.close()


def test_a_reference_that_does_not_parse_and_a_private_host() -> None:
    assert check_image("NOT AN IMAGE").status == "missing"
    assert check_image("127.0.0.1:5000/app:1").status == "unknown"


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("aarch64", "arm64"),
        ("x86_64", "amd64"),
        ("armv7l", "arm/v7"),
        ("armv6l", "arm/v6"),
        ("arm", "arm/v7"),
        ("armv8l", "arm64"),
        ("arm64", "arm64"),
        ("riscv64", "riscv64"),
        ("", None),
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


def test_a_build_is_read_once_and_half_an_answer_again(registry: dict[str, Any]) -> None:
    registry[f"{HUB}/manifests/latest"] = registry[f"{HUB}/manifests/17"]
    config = registry["https://cdn.example.com/cfg"]
    registry["https://cdn.example.com/cfg"] = (500, {}, {})
    assert check_image("postgres:17").ports == []
    registry["https://cdn.example.com/cfg"] = config
    registry["asked"].clear()
    # Two tags of one build, at the same time.
    facts = check_images(["postgres:17", "postgres:latest"])
    assert [item.ports for item in facts.values()] == [["5432/tcp"], ["5432/tcp"]]
    assert registry["asked"].count(f"GET {HUB}/manifests/{DIGEST}") == 1


def test_only_linux_builds_count(registry: dict[str, Any]) -> None:
    windows = {"digest": "sha256:win", "platform": {"os": "windows", "architecture": "amd64"}}
    arm = {"digest": "sha256:amd", "platform": {"os": "linux", "architecture": "arm64"}}
    registry[f"{HUB}/manifests/{DIGEST}"] = (200, {}, {"manifests": [windows, arm]})
    facts = check_image("postgres:17")
    assert (facts.architectures, facts.ports) == (["arm64"], ["5432/tcp"])
    image_check._known.clear()
    registry[f"{HUB}/manifests/{DIGEST}"] = (200, {}, {"manifests": [windows]})
    facts = check_image("postgres:17")
    assert facts.status == "missing" and "no Linux build" in (facts.message or "")
    # An image of one build says it in its config.
    registry[f"{HUB}/manifests/{DIGEST}"] = (200, {}, {"config": {"digest": "sha256:cfg"}})
    registry["https://cdn.example.com/cfg"] = (200, {}, {**CONFIG, "os": "windows"})
    assert check_image("postgres:17").status == "missing"
    assert image_check.no_linux_build("a", []) is None
    assert image_check.no_linux_build("a", [{"os": "unknown"}, {"os": "linux"}]) is None
