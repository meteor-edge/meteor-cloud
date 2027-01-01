"""Stacks: Compose artifacts rendered from the stack builder's services."""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.artifacts.dependencies import get_artifact_service
from app.artifacts.image_digest import DigestResolutionError
from app.artifacts.kinds import ArtifactKind, validate_artifact_spec
from app.artifacts.models import Artifact
from app.artifacts.service import ArtifactService
from app.artifacts.stacks import compose_document, render_compose, secret_warnings, to_yaml
from app.artifacts.stacks import compose_document as _document
from app.audit.models import AuditEvent
from app.core.exceptions import ValidationAppError
from app.deployments.install import effective_spec
from app.tenancy.models import Organization, OrganizationRole
from tests.conftest import add_member, auth_header, create_org_with_owner, create_user
from tests.storage import InMemoryObjectStorage
from tests.test_registry import HOST, registry_settings
from tests.test_registry_catalog import FakeRegistry

if TYPE_CHECKING:
    import httpx2 as httpx

A, B = "sha256:" + "a" * 64, "sha256:" + "b" * 64


def _load(text: str) -> Any:
    """Read YAML back with PyYAML when it is installed (it is not a dependency)."""
    yaml = pytest.importorskip("yaml")
    return yaml.safe_load(text)


def _stack_spec(**overrides: Any) -> dict[str, Any]:
    spec = validate_artifact_spec(
        ArtifactKind.DOCKER_COMPOSE, {"project_name": "camera", "services": CAMERA["services"], **overrides}
    )
    assert spec is not None
    return spec


@pytest.fixture
def fake_registry() -> FakeRegistry:
    return FakeRegistry()


@pytest.fixture
def stacks(
    client: TestClient, db_session: Session, fake_registry: FakeRegistry, object_storage: InMemoryObjectStorage
) -> list[str]:
    """Artifact service with this platform's registry faked and public digests resolved to B."""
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
        built.container_registry = fake_registry
        return built

    client.app.dependency_overrides[get_artifact_service] = service
    return asked


def _setup(client: TestClient, db_session: Session) -> tuple[Organization, dict[str, str]]:
    owner = create_user(db_session, email="owner@example.com")
    org, _ = create_org_with_owner(db_session, owner, slug="acme")
    return org, auth_header(client, "owner@example.com")


CAMERA = {
    "name": "camera-stack",
    "services": [
        {
            "name": "camera-app",
            "image": f"{HOST}/acme/camera-app:1.4",
            "environment": {"MQTT_HOST": "mqtt-bridge", "LOG_LEVEL": "info"},
            "ports": ["8080:80"],
            "volumes": ["frames:/var/lib/frames"],
            "depends_on": {"mqtt-bridge": "service_healthy"},
            "resources": {"memory_mb": 256, "cpu_millis": 500},
        },
        {
            "name": "mqtt-bridge",
            "image": "eclipse-mosquitto:2.0",
            "expose": ["1883"],
            "healthcheck": {"test": ["CMD", "mosquitto_sub", "-t", "$$SYS/#", "-C", "1"], "interval_seconds": 10},
            "restart": "always",
        },
    ],
}


def _save(
    client: TestClient, org_id: uuid.UUID, headers: dict[str, str], body: dict[str, Any] | None = None, **fields: Any
) -> httpx.Response:
    return client.post(
        f"/api/v1/organizations/{org_id}/artifacts/stacks", headers=headers, json={**(body or CAMERA), **fields}
    )


# ---------------------------------------------------------------- rendering
def _pinned_camera() -> dict:
    spec = _stack_spec()
    spec["services"][0]["image_digest"] = A
    spec["services"][1]["image_digest"] = B
    spec["registry_images"] = [f"{HOST}/acme/camera-app:1.4@{A}"]
    return spec


def test_render_writes_compose_with_pinned_images() -> None:
    spec = _pinned_camera()
    document = compose_document(spec)
    camera, bridge = document["services"]["camera-app"], document["services"]["mqtt-bridge"]
    # Registry images keep their tag (the agent pulls the digest and tags it); others carry the digest.
    assert camera["image"] == f"{HOST}/acme/camera-app:1.4"
    assert bridge["image"] == f"eclipse-mosquitto:2.0@{B}"
    assert camera["depends_on"] == {"mqtt-bridge": {"condition": "service_healthy"}}
    assert camera["deploy"] == {"resources": {"limits": {"cpus": "0.5", "memory": "256M"}}}
    assert camera["restart"] == "unless-stopped" and bridge["restart"] == "always"
    assert bridge["expose"] == ["1883"] and "ports" not in bridge
    assert bridge["healthcheck"] == {"test": ["CMD", "mosquitto_sub", "-t", "$$SYS/#", "-C", "1"], "interval": "10s"}
    assert document["volumes"] == {"frames": {}}
    # Services are on the stack's default network: no networks section unless asked for.
    assert "networks" not in document


def test_render_is_deterministic_text() -> None:
    text = render_compose(_pinned_camera())
    assert text == render_compose(_pinned_camera())
    assert text.startswith(
        "services:\n"
        "  camera-app:\n"
        f'    image: "{HOST}/acme/camera-app:1.4"\n'
        "    environment:\n"
        '      LOG_LEVEL: "info"\n'
        '      MQTT_HOST: "mqtt-bridge"\n'
        "    ports:\n"
        '      - "8080:80"\n'
    )
    assert text.endswith("volumes:\n  frames: {}\n")


def test_render_reads_back_as_the_same_document() -> None:
    spec = _pinned_camera()
    assert _load(render_compose(spec)) == _document(spec)


@pytest.mark.skipif(shutil.which("docker") is None, reason="docker CLI not installed")
def test_docker_compose_accepts_the_rendered_file(tmp_path: Path) -> None:
    probe = subprocess.run(["docker", "compose", "version"], capture_output=True, check=False)
    if probe.returncode != 0:
        pytest.skip("docker compose plugin not installed")
    spec = _pinned_camera()
    spec["services"][0]["networks"] = ["backend"]
    spec["services"][1]["networks"] = ["backend"]
    file = tmp_path / "compose.yaml"
    file.write_text(render_compose(spec))
    result = subprocess.run(
        ["docker", "compose", "-f", str(file), "-p", "camera", "config", "--format", "json"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    config = json.loads(result.stdout)
    camera = config["services"]["camera-app"]
    assert camera["image"] == f"{HOST}/acme/camera-app:1.4"
    assert camera["depends_on"]["mqtt-bridge"]["condition"] == "service_healthy"
    assert camera["ports"][0]["published"] == "8080" and camera["ports"][0]["target"] == 80
    assert config["services"]["mqtt-bridge"]["expose"] == ["1883"]
    assert set(config["networks"]) == {"backend"}


def test_yaml_quotes_whatever_could_change_meaning() -> None:
    document = {
        "services": {
            "web": {
                "environment": {"ENABLED": "yes", "COUNT": "007", "QUOTE": 'say "hi"\nbye', "EMPTY": ""},
                "command": ["sh", "-c", "echo: #1"],
                "labels": {},
            },
            "yes": {"ports": []},
        }
    }
    assert _load(to_yaml(document)) == document


def test_named_networks_are_declared() -> None:
    spec = validate_artifact_spec(
        ArtifactKind.DOCKER_COMPOSE,
        {
            "project_name": "shop",
            "services": [
                {"name": "web", "image": "nginx:1.27", "networks": ["frontend"]},
                {"name": "api", "image": "api:1", "networks": ["frontend", "backend"]},
            ],
        },
    )
    parsed = compose_document(spec)
    assert parsed["networks"] == {"backend": {}, "frontend": {}}
    assert parsed["services"]["api"]["networks"] == ["frontend", "backend"]


@pytest.mark.parametrize(
    ("services", "message"),
    [
        ([{"name": "a", "image": "x"}, {"name": "a", "image": "y"}], "two services are named a"),
        ([{"name": "a", "image": "x", "depends_on": {"b": "service_started"}}], "not a service of this stack"),
        ([{"name": "a", "image": "x", "depends_on": {"a": "service_started"}}], "cannot depend on itself"),
        (
            [
                {"name": "a", "image": "x", "depends_on": {"b": "service_started"}},
                {"name": "b", "image": "y", "depends_on": {"a": "service_started"}},
            ],
            "cycle",
        ),
        (
            [{"name": "a", "image": "x", "ports": ["80:80"]}, {"name": "b", "image": "y", "ports": ["80:8080"]}],
            "both publish host port 80",
        ),
        (
            [
                {"name": "a", "image": "x", "ports": ["0.0.0.0:80:80"]},
                {"name": "b", "image": "y", "ports": ["127.0.0.1:80:8080"]},
            ],
            "both publish host port 80",
        ),
        (
            [
                {"name": f"s{i}", "image": "x", "ports": [f"10.0.{i}.{j}:1000-1999:1000-1999" for j in range(11)]}
                for i in range(1)
            ],
            "at most 10000",
        ),
        ([{"name": "a", "image": "x", "ports": ["8080:http"]}], "is not a port"),
        ([{"name": "a", "image": "x", "ports": ["web:80"]}], "is not a port"),
        ([{"name": "a", "image": "x", "ports": ["8080:80/icmp"]}], "is not a port"),
        ([{"name": "a", "image": "x", "ports": ["8080:99999"]}], "is not a port"),
        ([{"name": "a", "image": "x", "ports": ["8090-8080:80"]}], "is not a port"),
        ([{"name": "a", "image": "x", "ports": ["0:80"]}], "is not a port"),
        ([{"name": "a", "image": "x", "expose": ["70000"]}], "container port"),
        (
            [
                {"name": "a", "image": "x", "ports": ["::1:80:80"]},
                {"name": "b", "image": "y", "ports": ["[::1]:80:81"]},
            ],
            "both publish host port 80",
        ),
        (
            [{"name": "a", "image": "x", "volumes": ["data:/data"], "binds": ["/opt/a:/data/"]}],
            "a volume and a host path are both mounted at /data",
        ),
        ([{"name": "a", "image": "x", "build": "."}], "Extra inputs"),
        ([{"name": "a", "image": "x", "volumes": ["/etc:/etc"]}], "not name:/path"),
        ([{"name": "a", "image": "x", "expose": ["http"]}], "container port"),
        ([{"name": "A b", "image": "x"}], "pattern"),
        ([{"name": "a", "image": "x", "healthcheck": {"test": ["curl"]}}], "CMD"),
    ],
)
def test_invalid_services_are_refused(services: list[dict[str, Any]], message: str) -> None:
    with pytest.raises(ValidationAppError) as raised:
        validate_artifact_spec(ArtifactKind.DOCKER_COMPOSE, {"project_name": "p", "services": services})
    assert message in raised.value.message


def test_ports_on_distinct_addresses_or_protocols_do_not_clash() -> None:
    services = [
        {"name": "a", "image": "x", "ports": ["127.0.0.1:80:80", "53:53"]},
        {"name": "b", "image": "y", "ports": ["127.0.0.2:80:80", "53:53/udp"]},
    ]
    assert validate_artifact_spec(ArtifactKind.DOCKER_COMPOSE, {"project_name": "p", "services": services})


def test_an_empty_command_is_kept_and_rendered() -> None:
    # command: [] turns the image's default command off; no command keeps it.
    spec = validate_artifact_spec(
        ArtifactKind.DOCKER_COMPOSE,
        {"project_name": "p", "services": [{"name": "a", "image": "x", "command": []}, {"name": "b", "image": "y"}]},
    )
    assert spec["services"][0]["command"] == [] and "command" not in spec["services"][1]
    rendered = compose_document(spec)["services"]
    assert rendered["a"]["command"] == [] and "command" not in rendered["b"]


def test_an_entrypoint_is_rendered_before_the_command() -> None:
    spec = validate_artifact_spec(
        ArtifactKind.DOCKER_COMPOSE,
        {"project_name": "p", "services": [{"name": "a", "image": "x", "entrypoint": ["sh"], "command": ["/s.sh"]}]},
    )
    rendered = compose_document(spec)["services"]["a"]
    assert list(rendered)[:3] == ["image", "entrypoint", "command"]
    assert rendered["entrypoint"] == ["sh"] and rendered["command"] == ["/s.sh"]


def test_shared_memory_size_is_rendered() -> None:
    spec = validate_artifact_spec(
        ArtifactKind.DOCKER_COMPOSE,
        {
            "project_name": "p",
            "services": [{"name": "a", "image": "x", "shm_size_mb": 256}, {"name": "b", "image": "y"}],
        },
    )
    services = compose_document(spec)["services"]
    assert services["a"]["shm_size"] == "256m" and "shm_size" not in services["b"]


def test_plain_text_secrets_are_flagged_but_references_are_not() -> None:
    spec = {
        "env": {"DB_PASSWORD": "hunter2"},
        "services": [
            {
                "name": "api",
                "environment": {"API_KEY": "abc", "TOKEN": "${TOKEN}", "MQTT_HOST": "broker", "SECRET": ""},
            },
            # A fallback is a value written into the stack; ${NAME:?message} is not.
            {
                "name": "db",
                "environment": {"DB_PASSWORD": "${DB_PASSWORD:-hunter2}", "DB_TOKEN": "${DB_TOKEN:?set it}"},
            },
        ],
    }
    found = [(w.service, w.field) for w in secret_warnings(spec)]
    assert found == [(None, "env.DB_PASSWORD"), ("api", "environment.API_KEY"), ("db", "environment.DB_PASSWORD")]


# ---------------------------------------------------------------------- API
def test_save_pins_images_renders_and_stores_the_file(
    client: TestClient,
    db_session: Session,
    stacks: list[str],
    fake_registry: FakeRegistry,
    object_storage: InMemoryObjectStorage,
) -> None:
    org, headers = _setup(client, db_session)
    fake_registry.push("acme/camera-app", "1.4")
    response = _save(client, org.id, headers, env={"MQTT_PASSWORD": "plain"})
    assert response.status_code == 201, response.text
    body = response.json()
    artifact = body["artifact"]
    assert (artifact["name"], artifact["version"], artifact["kind"], artifact["source"]) == (
        "camera-stack",
        "1",
        "docker_compose",
        "file",
    )
    assert artifact["file_name"] == "compose.yaml"
    spec = artifact["spec"]
    assert spec["project_name"] == "camera-stack"
    assert spec["registry_images"] == [f"{HOST}/acme/camera-app:1.4@{A}"]
    assert [s["image_digest"] for s in spec["services"]] == [A, B]
    assert stacks == ["eclipse-mosquitto:2.0"]
    # Empty fields are not stored.
    assert "networks" not in spec["services"][0] and "command" not in spec["services"][1]
    assert [w["code"] for w in body["warnings"]] == ["plain_text_secret"]

    row = db_session.get(Artifact, artifact["id"])
    stored, content_type = object_storage.objects[row.storage_key]
    assert stored == body["compose"].encode() and content_type == "application/yaml"
    assert row.checksum_sha256 == hashlib.sha256(stored).hexdigest() and row.size_bytes == len(stored)
    assert f'image: "eclipse-mosquitto:2.0@{B}"' in body["compose"]
    event = db_session.query(AuditEvent).filter_by(action="artifact.stack_save").one()
    assert event.metadata_["services"] == ["camera-app", "mqtt-bridge"]

    # The file downloads like any Compose artifact.
    download = client.get(f"/api/v1/organizations/{org.id}/artifacts/{artifact['id']}/download", headers=headers)
    assert download.status_code == 200 and download.content == stored


def test_saving_again_makes_the_next_version(
    client: TestClient, db_session: Session, stacks: list[str], fake_registry: FakeRegistry
) -> None:
    org, headers = _setup(client, db_session)
    fake_registry.push("acme/camera-app", "1.4")
    fake_registry.push("acme/camera-app", "1.5", "c")
    assert _save(client, org.id, headers).json()["artifact"]["version"] == "1"
    bumped = {
        **CAMERA,
        "services": [{**CAMERA["services"][0], "image": f"{HOST}/acme/camera-app:1.5"}, CAMERA["services"][1]],
    }
    second = _save(client, org.id, headers, body=bumped).json()["artifact"]
    assert second["version"] == "2"
    assert second["spec"]["registry_images"] == [f"{HOST}/acme/camera-app:1.5@sha256:{'c' * 64}"]
    # Names count up regardless of case; an explicit version is kept.
    assert (
        _save(client, org.id, headers, name="CAMERA-stack", version="2.0-rc1").json()["artifact"]["version"]
        == "2.0-rc1"
    )
    assert _save(client, org.id, headers).json()["artifact"]["version"] == "3"
    duplicate = _save(client, org.id, headers, version="3")
    assert duplicate.status_code == 409


def test_a_stack_without_whole_number_versions_needs_one(
    client: TestClient, db_session: Session, stacks: list[str], fake_registry: FakeRegistry
) -> None:
    org, headers = _setup(client, db_session)
    fake_registry.push("acme/camera-app", "1.4")
    assert _save(client, org.id, headers, version="beta").status_code == 201
    response = _save(client, org.id, headers)
    assert response.status_code == 422 and response.json()["error"]["code"] == "version_required"


def test_unknown_registry_image_and_unpinnable_images(
    client: TestClient, db_session: Session, stacks: list[str], fake_registry: FakeRegistry
) -> None:
    org, headers = _setup(client, db_session)
    missing = _save(client, org.id, headers)
    assert missing.status_code == 422 and missing.json()["error"]["code"] == "image_not_found"

    private = {"name": "private", "services": [{"name": "app", "image": "ghcr.io/private/app:1"}]}
    saved = _save(client, org.id, headers, body=private)
    assert saved.status_code == 201, saved.text
    assert [w["code"] for w in saved.json()["warnings"]] == ["image_not_pinned"]
    assert "image_digest" not in saved.json()["artifact"]["spec"]["services"][0]
    assert 'image: "ghcr.io/private/app:1"' in saved.json()["compose"]

    other_org = {"name": "x", "services": [{"name": "app", "image": f"{HOST}/someone-else/app:1"}]}
    refused = _save(client, org.id, headers, body=other_org)
    assert refused.status_code == 422 and "not an image of this organization" in refused.json()["error"]["message"]


def test_digest_in_the_reference_is_kept(client: TestClient, db_session: Session, stacks: list[str]) -> None:
    org, headers = _setup(client, db_session)
    body = {"name": "web", "services": [{"name": "web", "image": f"nginx:1.27@{A}"}]}
    service = _save(client, org.id, headers, body=body).json()["artifact"]["spec"]["services"][0]
    assert service["image_digest"] == A and "@" not in service["image"]
    # Nothing was looked up: the reference already named its digest.
    assert stacks == []


def test_preview_renders_without_saving(client: TestClient, db_session: Session, stacks: list[str]) -> None:
    org, headers = _setup(client, db_session)
    response = client.post(f"/api/v1/organizations/{org.id}/artifacts/stacks/preview", headers=headers, json=CAMERA)
    assert response.status_code == 200, response.text
    compose = response.json()["compose"]
    assert "  camera-app:\n" in compose and "  mqtt-bridge:\n" in compose
    assert db_session.query(Artifact).count() == 0 and stacks == []

    bad = client.post(
        f"/api/v1/organizations/{org.id}/artifacts/stacks/preview",
        headers=headers,
        json={"name": "x", "services": [{"name": "a", "image": "x", "build": "."}]},
    )
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "invalid_artifact_spec"


def test_the_compose_project_name_is_one_devices_accept(
    client: TestClient, db_session: Session, stacks: list[str]
) -> None:
    org, headers = _setup(client, db_session)
    url = f"/api/v1/organizations/{org.id}/artifacts/stacks/preview"
    services = [{"name": "a", "image": "nginx:1.27@sha256:" + "a" * 64}]
    dotted = client.post(url, headers=headers, json={"name": "Camera.V2", "services": services})
    assert dotted.status_code == 200, dotted.text
    assert dotted.json()["spec"]["project_name"] == "camera-v2"
    bad = client.post(url, headers=headers, json={"name": "x", "project_name": "My Stack", "services": services})
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "invalid_project_name"


def test_too_many_registry_images_are_refused_before_any_pin(
    client: TestClient, db_session: Session, stacks: list[str], fake_registry: FakeRegistry
) -> None:
    org, headers = _setup(client, db_session)
    for i in range(21):
        fake_registry.push(f"acme/img{i}", "1")
    services = [{"name": f"s{i}", "image": f"{HOST}/acme/img{i}:1"} for i in range(21)]
    response = _save(client, org.id, headers, {"name": "big", "services": services})
    assert response.status_code == 422 and "at most 20" in response.json()["error"]["message"]
    assert not [tag for tags in fake_registry.images.values() for tag in tags if tag.startswith("meteorcloud-pin-")]


def test_members_without_create_permission_cannot_save(
    client: TestClient, db_session: Session, stacks: list[str]
) -> None:
    org, _ = _setup(client, db_session)
    viewer = create_user(db_session, email="viewer@example.com")
    add_member(db_session, org, viewer, OrganizationRole.VIEWER)
    headers = auth_header(client, "viewer@example.com")
    assert _save(client, org.id, headers).status_code == 403
    # Preview only reads.
    assert (
        client.post(
            f"/api/v1/organizations/{org.id}/artifacts/stacks/preview", headers=headers, json=CAMERA
        ).status_code
        == 200
    )


def test_stack_spec_cannot_be_uploaded_or_changed_as_a_plain_version(
    client: TestClient, db_session: Session, stacks: list[str], fake_registry: FakeRegistry
) -> None:
    org, headers = _setup(client, db_session)
    upload = client.post(
        f"/api/v1/organizations/{org.id}/artifacts",
        headers=headers,
        data={
            "name": "s",
            "version": "1",
            "kind": "docker_compose",
            "spec": json.dumps({"project_name": "s", "services": [{"name": "a", "image": "x"}]}),
        },
        files={"file": ("compose.yaml", b"services: {}\n", "application/yaml")},
    )
    assert upload.status_code == 422 and upload.json()["error"]["code"] == "use_stack_builder"

    fake_registry.push("acme/camera-app", "1.4")
    artifact = _save(client, org.id, headers).json()["artifact"]
    changed = client.post(
        f"/api/v1/organizations/{org.id}/artifacts/{artifact['id']}/versions",
        headers=headers,
        json={"version": "9", "spec": {"project_name": "x"}},
    )
    assert changed.status_code == 422 and changed.json()["error"]["code"] == "use_stack_builder"
    # Copying it to another version without touching the spec is fine.
    copied = client.post(
        f"/api/v1/organizations/{org.id}/artifacts/{artifact['id']}/versions", headers=headers, json={"version": "9"}
    )
    assert copied.status_code == 201 and copied.json()["spec"] == artifact["spec"]


def test_deploy_spec_leaves_services_to_the_file(
    client: TestClient, db_session: Session, stacks: list[str], fake_registry: FakeRegistry
) -> None:
    org, headers = _setup(client, db_session)
    fake_registry.push("acme/camera-app", "1.4")
    artifact = db_session.get(Artifact, _save(client, org.id, headers).json()["artifact"]["id"])
    spec = effective_spec(artifact, {"env": {"LEVEL": "debug"}}, [])
    assert "services" not in spec
    assert spec["registry_images"] == [f"{HOST}/acme/camera-app:1.4@{A}"]
    assert spec["env"] == {"LEVEL": "debug"} and spec["project_name"] == "camera-stack"
    with pytest.raises(ValidationAppError):
        effective_spec(artifact, {"services": []}, [])


def test_stack_with_a_meteorhub_image(
    client: TestClient, db_session: Session, stacks: list[str], fake_registry: FakeRegistry
) -> None:
    org, headers = _setup(client, db_session)
    fake_registry.push("hub/gateway", "1.0")
    body = {"name": "gw", "services": [{"name": "gateway", "image": f"{HOST}/hub/gateway:1.0"}]}
    saved = _save(client, org.id, headers, body)
    assert saved.status_code == 201, saved.text
    artifact = db_session.query(Artifact).filter_by(organization_id=org.id, name="gw").one()
    assert artifact.spec["registry_images"] == [f"{HOST}/hub/gateway:1.0@{A}"]
