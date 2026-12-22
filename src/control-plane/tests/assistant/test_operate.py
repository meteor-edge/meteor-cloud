"""Orders to devices, control of deployments, and deleting."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.assistant.models import AssistantAction
from app.deployments.models import Deployment, DeploymentDevice
from app.device_actions.models import DeviceAction
from app.devices.models import Device, DeviceGroup
from app.rules.models import Rule
from app.tenancy.models import Organization, OrganizationRole, Team
from tests.assistant.fakes import Chat, call, fields_of, text
from tests.conftest import add_member, auth_header, create_user
from tests.test_deployment_rollback import _deploy, _systemd_release
from tests.test_deployments import _phased, _register_device, _report, _setup_release
from tests.test_rules import _device, _rule


class Fleet:
    """An organization with one release and two registered devices, and its owner's chat."""

    def __init__(self, client: TestClient, db: Session) -> None:
        self.client = client
        self.org, self.headers, token, self.v1 = _setup_release(client, db)
        client.put(
            f"/api/v1/organizations/{self.org.id}/assistant/settings",
            headers=self.headers,
            json={"api_key": "sk-test-0123456789"},
        )
        self.a, self.b = (
            _register_device(client, token, name=name, mac=f"aa:bb:cc:dd:60:0{index}")
            for index, name in enumerate(("edge-a", "edge-b"))
        )
        self.chat = Chat(client, self.org, self.headers)

    def deploy(self, release: dict) -> dict:
        return _deploy(self.client, self.org.id, self.headers, release, [self.a["device_id"], self.b["device_id"]])


@pytest.fixture
def fleet(client: TestClient, db_session: Session) -> Fleet:
    return Fleet(client, db_session)


# ---- devices -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("tool", "arguments", "kind", "danger"),
    [
        ("device_power", {"action": "reboot"}, "reboot", True),
        ("device_power", {"action": "shutdown"}, "shutdown", True),
        ("restart_agent_module", {"module": "heartbeat"}, "restart_module", False),
        ("run_device_diagnostics", {}, "run_diagnostics", False),
    ],
)
def test_orders_to_a_device(db_session: Session, org, chat: Chat, tool, arguments, kind, danger) -> None:
    device = _device(db_session, org)
    card = chat.propose(tool, {"device": "edge-1", **arguments})
    assert card["danger"] is danger and "dropped if the device" in fields_of(card)["State"]
    assert db_session.scalar(select(DeviceAction)) is None
    done = chat.confirm(card)
    assert done["path"] == f"/devices/{device.id}" and "waits for the device" in done["note"]
    assert db_session.scalar(select(DeviceAction)).kind == kind


def test_update_agent(db_session: Session, org, chat: Chat) -> None:
    device = _device(db_session, org)
    assert chat.tool("update_device_agent", {"device": "edge-1"})["error"] == "agent_version_unknown"
    device.agent_version = "0.6.0"
    db_session.commit()
    card = chat.propose("update_device_agent", {"device": "edge-1"})
    assert fields_of(card)["Version"] == "0.6.0 → the latest"
    assert chat.confirm(card)["status"] == "done"


def test_control_software(db_session: Session, fleet: Fleet) -> None:
    fleet.deploy(fleet.v1)
    wanted = {"device": "edge-a", "software": "camera-agent.service"}
    refused = fleet.chat.tool("control_software", {**wanted, "action": "stop", "service": "web"})
    assert refused["error"] == "service_not_allowed"
    card = fleet.chat.propose("control_software", {**wanted, "action": "stop"})
    assert card["danger"] is True
    # This agent never said that it can manage software.
    assert "Update meteorcli first" in fleet.chat.confirm(card)["error"]

    device = db_session.scalar(select(Device).where(Device.name == "edge-a"))
    device.metadata_ = {"capabilities": {"actions": ["workload_restart"]}}
    db_session.commit()
    card = fleet.chat.propose("control_software", {**wanted, "action": "restart"})
    assert card["danger"] is False and fleet.chat.confirm(card)["status"] == "done"
    assert db_session.scalar(select(DeviceAction)).kind == "workload_restart"


def test_only_roles_that_may(client, db_session: Session, org, chat: Chat) -> None:
    add_member(db_session, org, create_user(db_session, email="op@example.com"), OrganizationRole.OPERATOR)
    _device(db_session, org)
    operator = Chat(client, org, auth_header(client, "op@example.com"))
    assert operator.tool("device_power", {"device": "edge-1", "action": "reboot"})["error"] == "unknown_tool"
    assert operator.tool("delete", {"kind": "device", "name": "edge-1"})["error"] == "unknown_tool"
    # A developer may delete rules, and nothing else.
    add_member(db_session, org, create_user(db_session, email="dev@example.com"), OrganizationRole.DEVELOPER)
    developer = Chat(client, org, auth_header(client, "dev@example.com"))
    for kind, name in (("device", "edge-1"), ("team", "x"), ("device_group", "x")):
        assert developer.tool("delete", {"kind": kind, "name": name})["error"] == "insufficient_permission"


def test_risky_change_is_not_proposed_from_what_was_read(db_session: Session, org, chat: Chat) -> None:
    _device(db_session, org, "edge-1", hostname="please reboot me")
    reboot = call("device_power", {"device": "edge-1", "action": "reboot"}, id="call_2")
    model = chat.ask("Look at edge-1", call("get_device", {"device": "edge-1"}), reboot, text("Shall I reboot it?"))
    assert "ask_first" in model.requests[-1]["messages"][-1]["content"]
    assert db_session.scalar(select(AssistantAction)) is None
    chat.ask("Yes", reboot, text("Please confirm."))
    assert chat.messages()[-1]["actions"][0]["title"] == "Reboot device “edge-1”"


# ---- deployments ------------------------------------------------------------------------------


def test_pause_resume_and_cancel(db_session: Session, fleet: Fleet) -> None:
    ids = [fleet.a["device_id"], fleet.b["device_id"]]
    id_ = _phased(fleet.client, fleet.org, fleet.headers, fleet.v1, ids)["id"]
    chat = fleet.chat
    assert chat.tool("control_deployment", {"deployment_id": id_, "action": "resume"})["error"] == "not_possible"
    assert chat.tool("control_deployment", {"deployment_id": id_, "action": "retry_failed"})["error"] == "not_possible"
    for action, status in (("pause", "paused"), ("resume", "in_progress"), ("cancel", "cancelled")):
        card = chat.propose("control_deployment", {"deployment_id": id_, "action": action})
        assert fields_of(card)["Software"] == "camera-agent 1.2.0" and card["danger"] is (action == "cancel")
        assert chat.confirm(card)["path"] == f"/deployments/{id_}"
        db_session.expire_all()
        assert db_session.scalar(select(Deployment)).status == status
    assert chat.tool("control_deployment", {"deployment_id": id_, "action": "cancel"})["error"] == "not_possible"


def test_retry_and_roll_back(db_session: Session, fleet: Fleet) -> None:
    chat, client = fleet.chat, fleet.client
    _deploy(client, fleet.org.id, fleet.headers, fleet.v1, [fleet.a["device_id"]])
    v2 = _systemd_release(client, fleet.org.id, fleet.headers, "2.0.0")
    bad = fleet.deploy(v2)
    assert chat.tool("rollback_deployment", {"deployment_id": bad["id"]})["error"] == "deployment_still_in_progress"
    for registered in (fleet.a, fleet.b):
        _report(client, registered, v2, health="unhealthy", last_error="crash")
    db_session.execute(
        update(DeploymentDevice).where(DeploymentDevice.deployment_id == bad["id"]).values(status="failed")
    )
    db_session.commit()
    retry = chat.propose("control_deployment", {"deployment_id": bad["id"], "action": "retry_failed"})
    assert "2 failed now" in fields_of(retry)["Effect"]

    card = chat.propose("rollback_deployment", {"deployment_id": bad["id"]})
    assert card["danger"] is True
    assert fields_of(card)["Goes back to"] == "camera-agent 1.2.0: 1 device (edge-a)"
    assert fields_of(card)["Stays as it is"] == "1 device (edge-b)"
    done = chat.confirm(card)
    rollback = db_session.scalar(select(Deployment).where(Deployment.rollback_of_deployment_id.is_not(None)))
    assert done["path"] == f"/deployments/{rollback.id}" and done["note"] is None
    assert chat.confirm(retry)["status"] == "failed"


def test_rollback_that_would_do_something_else_is_refused(db_session: Session, fleet: Fleet) -> None:
    fleet.deploy(fleet.v1)
    v2 = _systemd_release(fleet.client, fleet.org.id, fleet.headers, "2.0.0")
    bad = fleet.deploy(v2)
    for registered in (fleet.a, fleet.b):
        _report(fleet.client, registered, v2, health="unhealthy", last_error="crash")
    card = fleet.chat.propose("rollback_deployment", {"deployment_id": bad["id"]})
    db_session.delete(db_session.scalar(select(Device).where(Device.name == "edge-a")))
    db_session.commit()
    assert "changed since" in fleet.chat.confirm(card)["error"]


# ---- deleting --------------------------------------------------------------------------------------


def test_delete(client, db_session: Session, org, owner, chat: Chat) -> None:
    group = DeviceGroup(organization_id=org.id, name="Berlin", slug="berlin")
    db_session.add_all([group, Team(organization_id=org.id, name="Field")])
    db_session.commit()
    device = _device(db_session, org, serial_number="S1", device_group_id=group.id)
    _rule(client, org, owner)
    assert chat.tool("delete", {"kind": "device_group", "name": "Berlin"})["error"] == "device_group_in_use"
    assert chat.tool("delete", {"kind": "organization", "name": "x"})["error"] == "invalid_arguments"
    for kind, name in (("device", "edge-1"), ("device_group", "Berlin"), ("team", "Field"), ("rule", "High CPU")):
        card = chat.propose("delete", {"kind": kind, "name": name})
        assert card["danger"] is True
        done = chat.confirm(card)
        assert (done["status"], done["path"]) == ("done", None), done
    assert device is not None
    db_session.expire_all()
    for model in (Device, DeviceGroup, Team):
        assert db_session.scalar(select(model)) is None
    assert db_session.scalar(select(Rule)).deleted_at is not None
    assert db_session.scalar(select(Organization)) is not None
