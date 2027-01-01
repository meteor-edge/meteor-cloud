"""Creating a deployment from the chat."""

from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.artifacts.models import Artifact
from app.assistant.models import AssistantAction
from app.authorization.service import AuthzService
from app.core.config import get_settings
from app.deployments.models import Deployment
from app.deployments.secrets import DeploymentSecrets
from app.deployments.software_models import DeviceSoftware
from app.devices.models import Device, DeviceGroup, DeviceType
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
        "50% → 100% of the devices, 30 minutes apart. It pauses when 10% or more of the finished devices failed."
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


def test_different_settings_need_separate_deployments(fleet: Fleet, db_session: Session) -> None:
    v1 = _web(fleet, "1.0")
    _deploy(fleet, v1, [fleet.a], overrides={"env": {"SITE": "a"}})
    _web(fleet, "2.0")
    both = fleet.chat.tool("create_deployment", {"artifact": "web", "devices": ["edge-a", "edge-b"]})
    assert both["error"] == "settings_differ" and "edge-a" in both["message"]
    for name in ("edge-a", "edge-b"):
        fleet.chat.propose("create_deployment", {"artifact": "web", "devices": [name]})
    # A device that is left out anyway does not count.
    db_session.scalar(select(Device).where(Device.name == "edge-b")).metadata_ = {"capabilities": {"docker": False}}
    db_session.commit()
    card = fleet.chat.propose("create_deployment", {"artifact": "web", "devices": ["edge-a", "edge-b"]})
    assert "edge-b" in fields_of(card)["Left out"]


def test_settings_equal_to_the_defaults_are_no_own_settings(fleet: Fleet) -> None:
    v1 = _web(fleet, "1.0")
    _deploy(fleet, v1, [fleet.a], overrides={"container_name": "web", "ports": ["80:80"], "env": {}})
    _deploy(fleet, v1, [fleet.b])
    _web(fleet, "2.0")
    card = fleet.chat.propose("create_deployment", {"artifact": "web", "devices": ["edge-a", "edge-b"]})
    assert "Keeps the settings the devices have now" not in fields_of(card)


def test_software_that_runs_twice(fleet: Fleet) -> None:
    v1 = _web(fleet, "1.0")
    for index, name in enumerate(("web-a", "web-b")):
        _deploy(fleet, v1, [fleet.a], overrides={"container_name": name, "ports": [f"80{index}:80"]})
    refused = fleet.chat.tool("create_deployment", {"artifact": "web", "devices": ["edge-a"]})
    assert refused["error"] == "runs_more_than_once" and "Deployments page" in refused["message"]


def test_settings_of_the_version_that_runs_after_a_failed_update(fleet: Fleet, db_session: Session) -> None:
    good = _deploy(fleet, _web(fleet, "1.0"), [fleet.a], secrets={"DB_PASSWORD": "good-one"})
    _deploy(fleet, _web(fleet, "1.1"), [fleet.a], secrets={"DB_PASSWORD": "bad-one"})
    row = db_session.scalar(select(DeviceSoftware))
    row.installed_deployment_id, row.sync_status = uuid.UUID(good["id"]), "failed"
    db_session.commit()
    _web(fleet, "1.2")
    card = fleet.chat.propose("create_deployment", {"artifact": "web", "devices": ["edge-a"]})
    assert fields_of(card)["Last update failed, still runs"] == "web 1.0: 1 device (edge-a)"
    fleet.chat.confirm(card)
    deployment = db_session.scalar(select(Deployment).order_by(Deployment.created_at.desc()).limit(1))
    assert DeploymentSecrets(db_session, get_settings()).values(deployment.id) == {"DB_PASSWORD": "good-one"}


def test_values_are_not_in_an_error(fleet: Fleet) -> None:
    own = {"env": {"PIN": "4711"}, "volumes": ["data:/data"]}
    _deploy(fleet, _web(fleet, "1.0"), [fleet.a], overrides=own)
    spec = {"container_name": "web", "image": "nginx:2.0", "binds": ["/srv:/data"]}
    make_artifact(fleet.client, fleet.org.id, fleet.headers, name="web", kind="docker", version="2.0", spec=spec)
    refused = fleet.chat.tool("create_deployment", {"artifact": "web", "devices": ["edge-a"]})
    assert refused["error"] == "settings_do_not_fit" and "4711" not in str(refused)


def test_version_that_fits_the_device_type(fleet: Fleet, db_session: Session) -> None:
    pi, intel = (DeviceType(organization_id=fleet.org.id, name=name, slug=name.lower()) for name in ("Pi", "Intel"))
    db_session.add_all([pi, intel])
    db_session.flush()
    db_session.scalar(select(Device).where(Device.name == "edge-a")).device_type_id = pi.id
    for version, device_type in (("2.0.0", pi), ("2.0.0-x86", intel)):
        release = _systemd_release(fleet.client, fleet.org.id, fleet.headers, version)
        db_session.get(Artifact, uuid.UUID(release["id"])).device_types = [device_type]
    db_session.commit()
    arguments = {"artifact": "camera-agent", "devices": ["edge-a"]}
    assert "camera-agent 2.0.0 " in fleet.chat.propose("create_deployment", arguments)["title"]
    refused = fleet.chat.tool("create_deployment", {**arguments, "version": "2.0.0-x86"})
    assert refused == {
        "error": "device_type_mismatch",
        "message": "edge-a is a Pi; camera-agent 2.0.0-x86 is for Intel.",
    }
    # With a device it does fit, the other one is left out, also when their settings differ.
    db_session.scalar(select(Device).where(Device.name == "edge-b")).device_type_id = intel.id
    db_session.commit()
    both = {**arguments, "devices": ["edge-a", "edge-b"], "version": "2.0.0-x86"}
    card = fields_of(fleet.chat.propose("create_deployment", both))
    assert "edge-a is a Pi" in str(card["Left out"]) and "edge-b" in str(card["Installs on, and replaces"])


def test_a_tag_that_was_pushed_again(fleet: Fleet, db_session: Session) -> None:
    good, bad = _web(fleet, "latest"), _web(fleet, "pushed-later")
    moved = db_session.get(Artifact, uuid.UUID(bad["id"]))
    moved.version, moved.tag_moved_at = "latest", moved.created_at
    db_session.get(Artifact, uuid.UUID(good["id"])).image_digest = "sha256:" + "a" * 64
    db_session.commit()
    for version in ({}, {"version": "latest"}):
        card = fleet.chat.propose("create_deployment", {"artifact": "web", "devices": ["edge-a"], **version})
        assert fields_of(card)["Software"] == "web latest (sha256:aaaaaaaaaaaa)"


def test_two_artifacts_with_one_name(fleet: Fleet) -> None:
    _web(fleet, "1.0")
    web = _web(fleet, "2.0")
    make_artifact(
        fleet.client, fleet.org.id, fleet.headers, name="web", kind="systemd", spec={"unit_name": "web.service"}
    )
    arguments = {"devices": ["edge-a"], "version": "1.0"}
    assert "kind docker" in fleet.chat.tool("create_deployment", {"artifact": "web", **arguments})["message"]
    for which in ({"artifact": "web", "kind": "docker"}, {"artifact": web["id"]}):
        assert "web 1.0 " in fleet.chat.propose("create_deployment", {**arguments, **which})["title"]


@pytest.mark.parametrize(
    ("rollout", "danger"),
    [({}, True), ({"batch_size": 99}, True), ({"percent_steps": [100]}, True), ({"percent_steps": [50, 100]}, False)],
)
def test_red_card_when_many_start_at_once(fleet: Fleet, monkeypatch, rollout, danger) -> None:
    monkeypatch.setattr("app.assistant.tools.deploy._MANY", 2)
    arguments = {"artifact": "camera-agent", "devices": ["edge-a", "edge-b"], **rollout}
    assert fleet.chat.propose("create_deployment", arguments)["danger"] is danger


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
