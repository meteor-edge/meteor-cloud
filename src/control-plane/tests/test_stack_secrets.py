"""Stack secrets: ${VAR}s whose values come with each Deploy, encrypted, for the agent's env file."""

from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.artifacts.kinds import ArtifactKind, validate_artifact_spec
from app.artifacts.models import Artifact
from app.core.exceptions import ValidationAppError
from app.deployments.install import effective_spec
from app.deployments.service import DeploymentService
from app.devices.models import Device
from tests.test_stacks import _setup, fake_registry, stacks  # noqa: F401

STACK = {
    "name": "db-stack",
    "secret_env": ["DB_PASSWORD"],
    "services": [
        {"name": "db", "image": "postgres:16", "environment": {"POSTGRES_PASSWORD": "${DB_PASSWORD}"}},
        {"name": "api", "image": "api:1", "environment": {"DATABASE_URL": "postgres://app:${DB_PASSWORD}@db/app"}},
    ],
}


def _save(client: TestClient, org, headers, body=None, **fields):
    return client.post(
        f"/api/v1/organizations/{org.id}/artifacts/stacks", headers=headers, json={**(body or STACK), **fields}
    )


def test_secret_names_are_validated() -> None:
    with pytest.raises(ValidationAppError, match="in env and in secret_env"):
        validate_artifact_spec(
            ArtifactKind.DOCKER_COMPOSE,
            {"project_name": "p", "env": {"A": "1"}, "secret_env": ["A"], "services": [{"name": "x", "image": "x"}]},
        )
    with pytest.raises(ValidationAppError, match="once each"):
        validate_artifact_spec(ArtifactKind.DOCKER_COMPOSE, {"project_name": "p", "secret_env": ["A", "A"]})


def test_references_are_not_flagged_and_names_are_stored(
    client: TestClient,
    db_session: Session,
    stacks: list[str],  # noqa: F811
) -> None:
    org, headers = _setup(client, db_session)
    saved = _save(client, org, headers)
    assert saved.status_code == 201, saved.text
    body = saved.json()
    assert body["artifact"]["spec"]["secret_env"] == ["DB_PASSWORD"]
    assert body["warnings"] == []
    # The file references the secret; its value is never in the stack.
    assert 'POSTGRES_PASSWORD: "${DB_PASSWORD}"' in body["compose"]


def test_deploy_needs_every_declared_secret(
    client: TestClient,
    db_session: Session,
    stacks: list[str],  # noqa: F811
) -> None:
    org, headers = _setup(client, db_session)
    artifact = db_session.get(Artifact, _save(client, org, headers).json()["artifact"]["id"])
    with pytest.raises(ValidationAppError) as raised:
        effective_spec(artifact, {}, [])
    assert raised.value.code == "secrets_missing" and "DB_PASSWORD" in raised.value.message
    spec = effective_spec(artifact, {}, ["DB_PASSWORD"])
    assert spec["secret_env"] == ["DB_PASSWORD"] and "services" not in spec
    # Extra secrets are fine; they also land in the env file.
    assert effective_spec(artifact, {}, ["DB_PASSWORD", "API_TOKEN"])["secret_env"] == ["API_TOKEN", "DB_PASSWORD"]
    with pytest.raises(ValidationAppError, match="env and in secrets"):
        effective_spec(artifact, {"env": {"DB_PASSWORD": "x"}}, ["DB_PASSWORD"])


def test_deploy_stores_the_values_and_the_agent_gets_them(
    client: TestClient,
    db_session: Session,
    stacks: list[str],  # noqa: F811
) -> None:
    org, headers = _setup(client, db_session)
    artifact = _save(client, org, headers).json()["artifact"]
    device = Device(organization_id=org.id, name="pi-1")
    db_session.add(device)
    db_session.commit()
    url = f"/api/v1/organizations/{org.id}/deployments"
    body = {"artifact_id": artifact["id"], "target": {"device_ids": [str(device.id)]}}
    missing = client.post(url, headers=headers, json=body)
    assert missing.status_code == 422 and missing.json()["error"]["code"] == "secrets_missing"
    created = client.post(url, headers=headers, json={**body, "secrets": {"DB_PASSWORD": "s3cret"}})
    assert created.status_code == 201, created.text
    deployment = created.json()
    assert deployment["secret_names"] == ["DB_PASSWORD"]
    assert "s3cret" not in created.text

    from app.core.config import get_settings
    from app.deployments.secrets import DeploymentSecrets

    values = DeploymentSecrets(db_session, get_settings()).for_device(
        device=device, workload_key="db-stack", deployment_id=uuid.UUID(deployment["id"])
    )
    assert values == {"DB_PASSWORD": "s3cret"}


def test_old_agents_are_skipped_for_stack_secrets() -> None:
    capabilities = {"deploy_kinds": ["docker_compose"], "deploy_features": ["compose_registry"]}
    device = Device(name="old", metadata_={"capabilities": capabilities})
    spec = {"project_name": "p", "secret_env": ["DB_PASSWORD"]}
    assert "too old" in DeploymentService.missing_feature(device, spec)
    device.metadata_["capabilities"]["deploy_features"].append("compose_secrets")
    assert DeploymentService.missing_feature(device, spec) is None
