"""Workload kinds and the settings a Deploy installs with (artifact defaults + overrides)."""

from __future__ import annotations

import pytest

from app.artifacts.kinds import ArtifactKind, ArtifactSource
from app.artifacts.models import Artifact
from app.core.exceptions import ValidationAppError
from app.deployments.install import default_workload_name, effective_spec
from app.deployments.kinds import (
    WorkloadKind,
    validate_workload_spec,
    workload_key_from_spec,
)

DIGEST = "sha256:" + "c" * 64


def test_systemd_spec_normalizes_unit_name() -> None:
    spec = validate_workload_spec(WorkloadKind.SYSTEMD, {"unit_name": "  cam.service  "})
    assert spec == {"unit_name": "cam.service", "start": True}


def test_systemd_spec_requires_unit_name() -> None:
    with pytest.raises(ValidationAppError) as exc:
        validate_workload_spec(WorkloadKind.SYSTEMD, {})
    assert exc.value.code == "invalid_deploy_spec"


def test_docker_compose_spec() -> None:
    spec = validate_workload_spec(
        WorkloadKind.DOCKER_COMPOSE,
        {"project_name": "stack", "env": {"FOO": "bar"}},
    )
    assert spec["project_name"] == "stack"
    assert spec["env"] == {"FOO": "bar"}


def _artifact(kind: ArtifactKind, source: ArtifactSource = ArtifactSource.FILE, **more) -> Artifact:
    return Artifact(name=more.pop("name", "team/web"), version="1.0", kind=kind, source=source, **more)


def test_overrides_go_on_top_of_the_artifact_defaults() -> None:
    artifact = _artifact(
        ArtifactKind.DOCKER,
        ArtifactSource.REGISTRY_IMAGE,
        image_ref="registry.test/acme/team/web:1.0",
        image_digest=DIGEST,
        spec={"container_name": "web", "ports": ["80:80"], "env": {"A": "1"}},
    )
    spec = effective_spec(artifact, {"env": {"A": "2"}, "ports": ["8080:80"]}, ["TOKEN"])
    assert spec["env"] == {"A": "2"} and spec["ports"] == ["8080:80"] and spec["container_name"] == "web"
    # The image comes from the artifact, pinned; secrets only by name.
    assert (spec["image"], spec["image_digest"], spec["registry"]) == (artifact.image_ref, DIGEST, "meteorcloud")
    assert spec["secret_env"] == ["TOKEN"]


def test_a_container_name_defaults_to_the_artifact_name() -> None:
    artifact = _artifact(ArtifactKind.DOCKER, ArtifactSource.EXTERNAL_IMAGE, image_ref="nginx:1.27")
    spec = effective_spec(artifact, {}, [])
    assert spec["container_name"] == "web" and spec["image"] == "nginx:1.27" and "registry" not in spec
    assert default_workload_name("Team/My App!") == "my-app"


@pytest.mark.parametrize(
    ("artifact", "overrides", "secrets", "code"),
    [
        (_artifact(ArtifactKind.DOCKER, image_ref="x"), {"image": "evil:1"}, [], "override_not_allowed"),
        (_artifact(ArtifactKind.DOCKER), {"secret_env": ["A"]}, [], "override_not_allowed"),
        (_artifact(ArtifactKind.DOCKER), {"env": {"A": "1"}}, ["A"], "invalid_deploy_spec"),
        (_artifact(ArtifactKind.DOCKER, image_ref="x"), {"env": "maybe"}, [], "invalid_deploy_spec"),
        (_artifact(ArtifactKind.OS_UPDATE, spec={"artifact_name": "os-2"}), {}, ["A"], "secrets_not_supported"),
        (_artifact(ArtifactKind.OS_IMAGE), {}, [], "artifact_not_deployable"),
    ],
)
def test_refused_settings(artifact: Artifact, overrides: dict, secrets: list[str], code: str) -> None:
    with pytest.raises(ValidationAppError) as exc:
        effective_spec(artifact, overrides, secrets)
    assert exc.value.code == code


def test_workload_keys() -> None:
    assert workload_key_from_spec(WorkloadKind.SYSTEMD, {"unit_name": "a.service"}) == "a.service"
    assert workload_key_from_spec(WorkloadKind.DOCKER, {"container_name": "nginx"}) == "nginx"
    assert workload_key_from_spec(WorkloadKind.DOCKER_COMPOSE, {"project_name": "app"}) == "app"


def test_health_check_gets_defaults_and_is_left_out_when_unset() -> None:
    spec = validate_workload_spec(
        WorkloadKind.DOCKER,
        {"container_name": "web", "image": "nginx", "health_check": {"http_url": "http://127.0.0.1/"}},
    )
    assert spec["health_check"] == {
        "timeout_seconds": 60,
        "stable_seconds": 10,
        "http_url": "http://127.0.0.1/",
        "rollback": True,
    }
    assert "health_check" not in validate_workload_spec(WorkloadKind.SYSTEMD, {"unit_name": "cam.service"})


@pytest.mark.parametrize(
    "health_check",
    [{"timeout_seconds": 1}, {"timeout_seconds": 99999}, {"http_url": "file:///etc/passwd"}, {"stable_seconds": -1}],
)
def test_health_check_limits(health_check: dict) -> None:
    with pytest.raises(ValidationAppError):
        validate_workload_spec(WorkloadKind.DOCKER_COMPOSE, {"project_name": "cam", "health_check": health_check})
