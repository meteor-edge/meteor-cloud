"""What each read tool returns, and what it must never return."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.applications.dependencies import get_data_plane_api
from app.assistant.tools import ALL_TOOLS, tools_for
from app.assistant.tools.base import MAX_RESULT_BYTES, NoArgs, Tool, render, run_tool
from app.assistant.tools.fleet import _with_empty_buckets
from app.authorization.catalog import SYSTEM_ROLES
from app.authorization.service import AuthzService
from app.deployments.models import Deployment, DeploymentDevice
from app.devices.history import FleetOnlineResponse, OnlineBucket
from app.devices.models import DeviceGroup
from app.tenancy.models import OrganizationRole
from tests.assistant.fakes import Chat
from tests.conftest import add_member, auth_header, create_user
from tests.test_device_telemetry import _FakeDataPlane
from tests.test_rules import _definition, _device, _rule, _send, _transition
from tests.test_rules_monitoring import _report

ROLE_PERMISSIONS = {role.key: role.permissions for role in SYSTEM_ROLES}


def _member(client: TestClient, db: Session, org, role: OrganizationRole) -> tuple[Chat, object]:
    email = f"{role.value}@example.com"
    membership = add_member(db, org, create_user(db, email=email), role)
    return Chat(client, org, auth_header(client, email)), membership


# ---- the registry --------------------------------------------------------------


def test_tools_are_well_formed() -> None:
    names = [tool.name for tool in ALL_TOOLS]
    assert len(names) == len(set(names))
    known = ROLE_PERMISSIONS["owner"]
    for tool in ALL_TOOLS:
        spec = tool.spec()["function"]
        assert spec["parameters"]["type"] == "object"
        text = json.dumps(spec)
        assert "$ref" not in text and '"null"' not in text and "$defs" not in text
        assert tool.permission is None or tool.permission in known, tool.name


def test_nothing_sensitive_is_a_tool() -> None:
    names = " ".join(tool.name for tool in ALL_TOOLS)
    for word in ("shell", "ssh", "wifi", "credential", "password", "api_key", "logs", "integration", "uninstall"):
        assert word not in names


def test_viewer_is_offered_less() -> None:
    viewer, owner = tools_for(ROLE_PERMISSIONS["viewer"]), tools_for(ROLE_PERMISSIONS["owner"])
    assert set(owner) == {tool.name for tool in ALL_TOOLS}
    assert set(owner) - set(viewer) == {
        "list_members",
        "list_teams",
        "get_team",
        "search_audit_log",
        "list_device_actions",
        "create_rule",
        "update_rule",
        "set_rule_enabled",
        "acknowledge_alerts",
        "silence_alerts",
        "end_silence",
        "update_device",
        "move_devices",
        "set_device_enabled",
        "create_device_group",
        "update_device_group",
        "create_registration_token",
        "revoke_registration_token",
        "approve_enrollments",
        "reject_enrollments",
        "invite_member",
        "change_member_access",
        "create_team",
        "update_team",
        "device_power",
        "update_device_agent",
        "restart_agent_module",
        "run_device_diagnostics",
        "control_software",
        "create_deployment",
        "control_deployment",
        "rollback_deployment",
        "delete",
    }


def test_large_results_are_cut_and_say_so() -> None:
    big = {"total": 900, "devices": [{"name": f"device-{i}", "note": "ü" * 900} for i in range(200)]}
    out = render(big)
    assert len(out.encode()) <= MAX_RESULT_BYTES
    body = json.loads(out)
    assert body["truncated"] is True and body["total"] == 900
    assert 1 <= len(body["devices"]) < 200 and len(body["devices"][0]["note"]) == 501

    nested = render({"readings": {f"k{i}": "x" * 100 for i in range(500)}})
    assert len(nested.encode()) <= MAX_RESULT_BYTES and json.loads(nested)["truncated"] is True


def test_a_crashing_tool_is_reported_not_raised() -> None:
    def crash(_ctx, _args):
        raise RuntimeError("secret detail")

    out = run_tool(Tool("crash", "", NoArgs, crash), "", None)
    assert json.loads(out)["error"] == "internal_error" and "secret" not in out


@pytest.mark.parametrize("arguments", ["{", "[]", '{"unknown": 1}', '{"page": "x"}'])
def test_bad_arguments_come_back_as_an_error(arguments: str) -> None:
    tool = tools_for(ROLE_PERMISSIONS["viewer"])["list_devices"]
    assert json.loads(run_tool(tool, arguments, None))["error"] == "invalid_arguments"


# ---- fleet -----------------------------------------------------------------------


@pytest.fixture
def fleet(db_session: Session, org):
    berlin = DeviceGroup(organization_id=org.id, name="Berlin", slug="berlin")
    db_session.add(berlin)
    db_session.flush()
    hot, cold, silent = (_device(db_session, org, name) for name in ("pump-hot", "pump-cold", "silent"))
    hot.device_group_id = berlin.id
    hot.labels = {"site": "north"}
    hot.credential_prefix = "mtr_secretprefix"
    _report(db_session, hot, cpu_percent=95.0, memory_percent=40.0)
    _report(db_session, cold, age=timedelta(hours=2), cpu_percent=99.0)
    db_session.commit()
    return SimpleNamespace(berlin=berlin, hot=hot, cold=cold, silent=silent)


def test_fleet_summary(chat: Chat, fleet) -> None:
    body = chat.tool("fleet_summary")
    assert {key: body[key] for key in ("devices", "online", "offline", "never_seen")} == {
        "devices": 3,
        "online": 1,
        "offline": 1,
        "never_seen": 1,
    }
    assert body["groups"] == [{"name": "Berlin", "devices": 1, "online": 1}]


def test_list_and_get_devices(chat: Chat, fleet) -> None:
    assert chat.tool("list_devices", {"status": "offline", "group": None})["total"] == 1
    body = chat.tool("list_devices", {"group": "berlin"})
    assert [(d["name"], d["group"], d["status"]) for d in body["devices"]] == [("pump-hot", "Berlin", "online")]
    assert chat.tool("list_devices", {"group": "Paris"})["error"] == "not_found"

    device = chat.tool("get_device", {"device": "PUMP-HOT"})
    assert device["readings"]["cpu_percent"] == 95.0 and device["labels"] == {"site": "north"}
    assert "secretprefix" not in json.dumps(device) and "credential" not in json.dumps(device)
    assert chat.tool("get_device", {"device": str(fleet.hot.id)})["name"] == "pump-hot"

    unclear = chat.tool("get_device", {"device": "pump"})
    assert unclear["error"] == "ambiguous" and "pump-hot" in unclear["message"] and "pump-cold" in unclear["message"]
    assert chat.tool("get_device", {"device": "nothing"})["error"] == "not_found"
    assert chat.tool("get_device", {"device": str(uuid.uuid4())})["error"] == "device_not_found"


def test_find_devices_by_metrics(chat: Chat, fleet) -> None:
    over_80 = {"conditions": [{"field": "cpu_percent", "operator": "gt", "value": 80}]}
    body = chat.tool("find_devices_by_metrics", over_80)
    assert body["matching"] == 1 and body["devices_checked"] == 3
    assert body["devices"][0]["name"] == "pump-hot" and body["devices"][0]["metrics"] == {"cpu_percent": 95.0}
    fields = [metric["field"] for metric in chat.tool("list_metrics", {"search": "cpu"})["metrics"]]
    assert "cpu_percent" in fields


def test_history_tools(client: TestClient, chat: Chat, fleet) -> None:
    client.app.dependency_overrides[get_data_plane_api] = lambda: _FakeDataPlane()
    body = chat.tool("get_device_telemetry", {"device": "pump-hot", "range": "7d"})
    assert [(s["metric"], s["avg"], s["min"], s["max"]) for s in body["series"]] == [("cpu_percent", 12.5, 3.0, 40.0)]

    client.app.dependency_overrides[get_data_plane_api] = lambda: None
    for name, arguments in (
        ("get_device_telemetry", {"device": "pump-hot"}),
        ("get_device_availability", {"device": "pump-hot"}),
        ("fleet_online_history", {}),
    ):
        assert "error" in chat.tool(name, arguments), name


def test_online_history_shows_outages() -> None:
    """The data plane sends no bucket for a time in which nothing was online."""
    start = datetime(2026, 1, 1, tzinfo=UTC)
    data = FleetOnlineResponse(
        range="24h",
        start=start,
        end=start + timedelta(hours=24, minutes=5),
        bucket_seconds=900,
        total_devices=5,
        online_now=5,
        buckets=[
            OnlineBucket(t=start + timedelta(minutes=15 * i), devices=5) for i in range(96) if i not in (9, 10, 11)
        ],
    )
    points = _with_empty_buckets(data)
    # The bucket that has just begun is silent, not empty.
    assert len(points) == 96
    assert [t.hour * 60 + t.minute for t, devices in points if devices == 0] == [135, 150, 165]


def test_device_by_hostname(db_session: Session, chat: Chat, org) -> None:
    for number in [*range(10, 25), 1]:
        name = f"a-{number}" if number > 1 else "zebra"
        _device(db_session, org, name, hostname=f"edge-{number}")
    assert chat.tool("get_device", {"device": "edge-1"})["name"] == "zebra"


def test_registration_and_enrollment(client: TestClient, chat: Chat, org) -> None:
    created = client.post(
        f"/api/v1/organizations/{org.id}/registration-tokens",
        headers=chat.headers,
        json={"name": "Workshop", "max_uses": 5},
    ).json()
    body = chat.tool("list_registration_tokens")
    assert body["tokens"][0]["name"] == "Workshop"
    assert created["token"] not in json.dumps(body) and created["token_prefix"] not in json.dumps(body)
    assert chat.tool("list_enrollment_requests", {"status": "pending"}) == {"total": 0, "requests": []}


# ---- rules, alerts, deployments ----------------------------------------------------


def test_rules_and_alerts(client: TestClient, db_session: Session, chat: Chat, org, fleet) -> None:
    rule = _rule(client, org, chat.headers)
    _send(client, _transition(rule, fleet.hot, "firing", 1))

    assert [r["name"] for r in chat.tool("list_rules")["rules"]] == ["High CPU"]
    assert chat.tool("get_rule", {"rule": "high cpu"})["definition"]["condition"]
    assert chat.tool("alert_summary")["firing"] == 1
    alerts = chat.tool("list_alerts", {"active": True, "device": "pump-hot"})["alerts"]
    assert [(a["device"], a["rule_name"], a["status"]) for a in alerts] == [("pump-hot", "High CPU", "firing")]
    assert chat.tool("get_alert", {"alert_id": alerts[0]["id"]})["events"]
    assert chat.tool("list_alerts", {"active": False})["alerts"] == []
    assert chat.tool("find_devices_by_metrics", {"alerts": "active"})["devices"][0]["alerts"]
    assert chat.tool("list_silences")["total"] == 0


def test_webhook_params_are_not_shown(client: TestClient, chat: Chat, org) -> None:
    channel = client.post(
        f"/api/v1/organizations/{org.id}/notification-integrations",
        headers=chat.headers,
        json={"kind": "webhook", "name": "Pager", "url": "https://hooks.example.com/x"},
    ).json()
    action = {"type": "webhook", "integration_id": channel["id"], "params": {"routing_key": "R0UTINGSECRET"}}
    _rule(client, org, chat.headers, _definition(actions=[action]))
    body = chat.tool("get_rule", {"rule": "High CPU"})
    assert body["definition"]["actions"][0]["params"] == ["routing_key"]
    assert "R0UTINGSECRET" not in json.dumps(body)


def test_channels_do_not_show_addresses(client: TestClient, chat: Chat, org) -> None:
    created = client.post(
        f"/api/v1/organizations/{org.id}/notification-integrations",
        headers=chat.headers,
        json={"kind": "webhook", "name": "Ops", "url": "https://hooks.example.com/T0/secretpath"},
    )
    assert created.status_code == 201, created.text
    body = chat.tool("list_notification_channels")
    assert body["channels"][0]["name"] == "Ops" and "secretpath" not in json.dumps(body)


def test_deployments_do_not_show_the_spec(client: TestClient, db_session: Session, chat: Chat, org, fleet) -> None:
    artifact = client.post(
        f"/api/v1/organizations/{org.id}/artifacts",
        headers=chat.headers,
        data={"name": "camera", "version": "1.2.0"},
        files={"file": ("camera.deb", b"x", "application/octet-stream")},
    )
    assert artifact.status_code == 201, artifact.text
    deployment = Deployment(
        organization_id=org.id,
        artifact_id=uuid.UUID(artifact.json()["id"]),
        kind="systemd",
        workload_key="camera",
        name="Camera rollout",
        spec={"environment": {"DB_PASSWORD": "hunter2"}},
        overrides={"env": {"DB_PASSWORD": "hunter2"}},
        target={},
        rollout={},
        status="in_progress",
        provider="native",
    )
    db_session.add(deployment)
    db_session.flush()
    for device, status, problem in ((fleet.cold, "succeeded", None), (fleet.hot, "failed", "disk full")):
        db_session.add(
            DeploymentDevice(
                deployment_id=deployment.id,
                device_id=device.id,
                status=status,
                last_error=problem,
            )
        )
    db_session.commit()

    listed = chat.tool("list_deployments", {"device": "pump-hot"})
    assert listed["total"] == 1 and listed["deployments"][0]["artifact"] == "camera 1.2.0"
    body = chat.tool("get_deployment", {"deployment_id": str(deployment.id)})
    assert [(d["device_name"], d["status"]) for d in body["device_results"]] == [
        ("pump-hot", "failed"),
        ("pump-cold", "succeeded"),
    ]
    assert body["device_results"][0]["last_error"] == "disk full"
    assert "hunter2" not in json.dumps([listed, body])
    assert chat.tool("list_artifacts", {"search": "cam"})["artifacts"][0]["latest"]["version"] == "1.2.0"
    assert chat.tool("list_device_software", {"device": "pump-hot"})["total"] == 0


# ---- organization ------------------------------------------------------------------


def test_people_docs_and_audit(client: TestClient, chat: Chat, org) -> None:
    assert chat.tool("get_organization")["name"] == org.name
    assert chat.tool("list_members")["members"][0]["role"] == "Owner"
    team = client.post(f"/api/v1/organizations/{org.id}/teams", headers=chat.headers, json={"name": "Field"})
    assert team.status_code == 201, team.text
    assert chat.tool("list_teams")["teams"][0]["name"] == "Field"
    assert chat.tool("get_team", {"team": "field"})["name"] == "Field"
    assert chat.tool("who_am_i")["role"] == "Owner"
    events = chat.tool("search_audit_log", {"action": "assistant."})["events"]
    assert events[0]["action"] == "assistant.settings.update" and "metadata" not in events[0]
    sections = chat.tool("search_docs", {"query": "connect a device with a registration token"})["sections"]
    assert sections and all(section["url"] and section["text"] for section in sections)


# ---- who may see what ----------------------------------------------------------------


def test_every_viewer_tool_works_for_a_viewer(client: TestClient, db_session: Session, chat: Chat, org, fleet) -> None:
    """A tool offered to a role must not then be refused by its service."""
    viewer, _ = _member(client, db_session, org, OrganizationRole.VIEWER)
    for tool in tools_for(ROLE_PERMISSIONS["viewer"]).values():
        if not tool.args.model_json_schema().get("required"):
            body = viewer.tool(tool.name)
            assert body.get("error") in (None, "telemetry_unavailable"), (tool.name, body)


def test_a_tool_the_role_lacks_is_not_run(client: TestClient, db_session: Session, chat: Chat, org) -> None:
    viewer, _ = _member(client, db_session, org, OrganizationRole.VIEWER)
    assert viewer.tool("list_members")["error"] == "unknown_tool"


def test_group_scope_limits_every_answer(client: TestClient, db_session: Session, chat: Chat, org, fleet) -> None:
    viewer, membership = _member(client, db_session, org, OrganizationRole.VIEWER)
    AuthzService(db_session).replace_device_group_scope(membership, [fleet.berlin.id])
    db_session.commit()
    assert viewer.tool("fleet_summary")["devices"] == 1
    assert [d["name"] for d in viewer.tool("list_devices")["devices"]] == ["pump-hot"]
    assert viewer.tool("find_devices_by_metrics")["matching"] == 1
    assert "error" in viewer.tool("get_device", {"device": str(fleet.cold.id)})
    assert viewer.tool("get_device", {"device": "pump-cold"})["error"] == "not_found"
    assert viewer.tool("fleet_online_history")["error"] == "fleet_scope_required"
    assert viewer.tool("who_am_i")["access"] == "devices in some groups only"
    assert all("device_count" not in item for item in viewer.tool("list_device_types")["types"])

    groups = {member["role"]: member["device_groups"] for member in chat.tool("list_members")["members"]}
    assert groups == {"Owner": "all", "Viewer": ["Berlin"]}
    fleet.hot.device_group_id = None
    db_session.flush()
    db_session.delete(fleet.berlin)
    db_session.commit()
    groups = {member["role"]: member["device_groups"] for member in chat.tool("list_members")["members"]}
    assert groups["Viewer"] == []  # sees nothing, not everything


def test_other_organizations_are_out_of_reach(client: TestClient, db_session: Session, chat: Chat, fleet) -> None:
    from tests.test_rules import _org

    other, _headers = _org(client, db_session, "other@example.com")
    foreign = _device(db_session, other, "foreign")
    db_session.commit()
    assert chat.tool("get_device", {"device": str(foreign.id)})["error"] == "device_not_found"
    assert chat.tool("get_device", {"device": "foreign"})["error"] == "not_found"
