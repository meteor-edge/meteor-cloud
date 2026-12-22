"""Creating a deployment from the chat."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.assistant.models import AssistantAction
from app.authorization.service import AuthzService
from app.core.config import get_settings
from app.deployments.models import Deployment
from app.deployments.secrets import DeploymentSecrets
from app.devices.models import Device, DeviceGroup
from app.tenancy.models import OrganizationRole
from tests.assistant.fakes import Chat, fields_of
from tests.assistant.test_operate import Fleet
from tests.conftest import add_member, auth_header, create_user
from tests.deploy_helpers import make_artifact
from tests.test_deployment_rollback import _systemd_release


@pytest.fixture
def fleet(client: TestClient, db_session: Session) -> Fleet:
    return Fleet(client, db_session)


def _count(db: Session) -> int:
    return db.scalar(select(func.count()).select_from(Deployment))


def _web(fleet: Fleet, version: str) -> dict:
    spec = {"container_name": "web", "image": f"nginx:{version}", "ports": ["80:80"]}
    return make_artifact(
        fleet.client, fleet.org.id, fleet.headers, name="web", kind="docker", version=version, spec=spec
    )


def _deploy(fleet: Fleet, release: dict, devices: list[dict], **body) -> dict:
    created = fleet.client.post(
        f"/api/v1/organizations/{fleet.org.id}/deployments",
        headers=fleet.headers,
        json={
            "artifact_id": release["id"],
            "target": {"device_ids": [device["device_id"] for device in devices]},
            **body,
        },
    )
    assert created.status_code == 201, created.text
    return created.json()


def test_update_to_the_newest_version(fleet: Fleet, db_session: Session) -> None:
    _deploy(fleet, fleet.v1, [fleet.a])
    v2 = _systemd_release(fleet.client, fleet.org.id, fleet.headers, "2.0.0")
    card = fleet.chat.propose("create_deployment", {"artifact": "Camera-Agent", "devices": ["edge-a", "edge-b"]})
    assert card["title"] == "Deploy camera-agent 2.0.0 to 2 devices" and card["danger"] is False
    fields = fields_of(card)
    assert fields["Installs on, and replaces"].splitlines() == [
        "camera-agent 1.2.0: 1 device (edge-a)",
        "Nothing yet: 1 device (edge-b)",
    ]
    assert fields["Rollout"] == "All at once"
    assert _count(db_session) == 1

    done = fleet.chat.confirm(card)
    deployment = db_session.scalar(select(Deployment).order_by(Deployment.created_at.desc()).limit(1))
    assert done["path"] == f"/deployments/{deployment.id}"
    assert str(deployment.artifact_id) == v2["id"] and _count(db_session) == 2


def test_older_version_and_devices_left_out(fleet: Fleet, db_session: Session) -> None:
    _systemd_release(fleet.client, fleet.org.id, fleet.headers, "2.0.0")
    chat = fleet.chat
    assert "2.0.0, 1.2.0" in chat.tool(
        "create_deployment", {"artifact": "camera-agent", "version": "9", "devices": ["edge-a"]}
    ).get("message", "")
    db_session.scalar(select(Device).where(Device.name == "edge-b")).is_enabled = False
    db_session.commit()
    card = chat.propose(
        "create_deployment", {"artifact": "camera-agent", "version": "1.2.0", "devices": ["edge-a", "edge-b"]}
    )
    assert card["title"] == "Deploy camera-agent 1.2.0 to 1 device"
    assert "disabled" in fields_of(card)["Left out"] and "edge-b" in fields_of(card)["Left out"]


def test_rollout_in_steps(fleet: Fleet, db_session: Session) -> None:
    arguments = {"artifact": "camera-agent", "devices": ["edge-a", "edge-b"]}
    for wrong in (
        {"batch_size": 1, "percent_steps": [50, 100]},
        {"wait_minutes": 5},
        {"batch_size": 1, "pause_at_failed_percent": 5},
        {"percent_steps": [10, 50]},
    ):
        assert "error" in fleet.chat.tool("create_deployment", {**arguments, **wrong}), wrong
    card = fleet.chat.propose(
        "create_deployment",
        {**arguments, "percent_steps": [50, 100], "wait_minutes": 30, "pause_at_failed_percent": 10},
    )
    assert fields_of(card)["Rollout"] == (
        "50% → 100% of the devices, 30 minutes apart. It pauses when more than 10% failed."
    )
    fleet.chat.confirm(card)
    rollout = db_session.scalar(select(Deployment)).rollout
    assert rollout["strategy"] == "phased" and rollout["failure_threshold_percent"] == 10
    assert [phase["percent"] for phase in rollout["phases"]] == [50, 100]
    assert rollout["phases"][1]["delay_seconds"] == 1800 and len(rollout["activated_device_ids"]) == 1


def test_settings_and_secrets_are_kept_and_never_shown(fleet: Fleet, db_session: Session) -> None:
    v1 = _web(fleet, "1.0")
    first = {"overrides": {"env": {"MODE": "private-value"}}, "secrets": {"DB_PASSWORD": "hunter22"}}
    _deploy(fleet, v1, [fleet.a, fleet.b], **first)
    _web(fleet, "2.0")
    card = fleet.chat.propose("create_deployment", {"artifact": "web", "devices": ["edge-a", "edge-b"]})
    assert fields_of(card)["Keeps the settings the devices have now"] == "env, secret DB_PASSWORD"
    action = db_session.scalar(select(AssistantAction))
    assert "private-value" not in f"{card}{action.arguments}" and "hunter22" not in f"{card}{action.arguments}"
    fleet.chat.confirm(card)
    deployment = db_session.scalar(select(Deployment).order_by(Deployment.created_at.desc()).limit(1))
    assert deployment.overrides == first["overrides"] and deployment.spec["image"] == "nginx:2.0"
    assert DeploymentSecrets(db_session, get_settings()).values(deployment.id) == first["secrets"]


def test_different_settings_need_separate_deployments(fleet: Fleet) -> None:
    v1 = _web(fleet, "1.0")
    _deploy(fleet, v1, [fleet.a], overrides={"env": {"SITE": "a"}})
    _web(fleet, "2.0")
    both = fleet.chat.tool("create_deployment", {"artifact": "web", "devices": ["edge-a", "edge-b"]})
    assert both["error"] == "settings_differ" and "edge-a" in both["message"]
    for name in ("edge-a", "edge-b"):
        fleet.chat.propose("create_deployment", {"artifact": "web", "devices": [name]})


def test_refused_when_a_device_changed_since(fleet: Fleet, db_session: Session) -> None:
    v2 = _systemd_release(fleet.client, fleet.org.id, fleet.headers, "2.0.0")
    group = DeviceGroup(organization_id=fleet.org.id, name="Berlin", slug="berlin")
    db_session.add(group)
    db_session.flush()
    a, b = (db_session.scalar(select(Device).where(Device.name == name)) for name in ("edge-a", "edge-b"))
    a.device_group_id = group.id
    db_session.commit()
    arguments = {"artifact": "camera-agent", "device_groups": ["Berlin"]}
    card = fleet.chat.propose("create_deployment", arguments)
    assert fields_of(card)["Chosen by"] == "group Berlin (enabled devices only)"
    # Another device joined the group.
    b.device_group_id = group.id
    db_session.commit()
    refused = fleet.chat.confirm(card)
    assert refused["status"] == "failed" and "changed since" in refused["error"], refused
    # Someone else deployed to them.
    card = fleet.chat.propose("create_deployment", arguments)
    _deploy(fleet, v2, [fleet.a])
    assert fleet.chat.confirm(card)["status"] == "failed"
    assert _count(db_session) == 1


def test_scoped_member_reaches_only_their_devices(fleet: Fleet, client: TestClient, db_session: Session) -> None:
    group = DeviceGroup(organization_id=fleet.org.id, name="Berlin", slug="berlin")
    db_session.add(group)
    db_session.flush()
    db_session.scalar(select(Device).where(Device.name == "edge-a")).device_group_id = group.id
    user = create_user(db_session, email="dev@example.com")
    member = add_member(db_session, fleet.org, user, OrganizationRole.DEVELOPER)
    AuthzService(db_session).replace_device_group_scope(member, [group.id])
    db_session.commit()
    chat = Chat(client, fleet.org, auth_header(client, "dev@example.com"))
    assert chat.tool("create_deployment", {"artifact": "camera-agent", "devices": ["edge-b"]})["error"] == "not_found"
    assert chat.tool("create_deployment", {"artifact": "camera-agent"})["error"] == "no_target"
    card = chat.propose("create_deployment", {"artifact": "camera-agent", "devices": ["edge-a"]})
    assert chat.confirm(card)["status"] == "done"
