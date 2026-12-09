"""Uninstall: owners and admins remove a deployment's software from the devices where it is current."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.audit.models import AuditEvent
from app.deployments.models import Deployment
from app.deployments.software_models import DeviceSoftware
from app.device_actions.models import DeviceAction
from app.tenancy.models import OrganizationRole
from tests.test_deployment_rollback import _deploy, _systemd_release
from tests.test_software_detail import KEY, KINDS, _Device

UNINSTALL_KINDS = [*KINDS, "workload_uninstall"]


def _device(client: TestClient, db: Session, kinds: list[str] | None = UNINSTALL_KINDS) -> _Device:
    return _Device(client, db, kinds=kinds)


def _url(d: _Device, deployment_id: str | None = None) -> str:
    return f"/api/v1/organizations/{d.org.id}/deployments/{deployment_id or d.deployment['id']}"


def _uninstall(d: _Device, headers: dict | None = None, deployment_id: str | None = None, **body):
    return d.client.post(f"{_url(d, deployment_id)}/uninstall", headers=headers or d.headers, json=body)


def _software(d: _Device) -> DeviceSoftware | None:
    d.db.expire_all()
    return d.db.scalar(select(DeviceSoftware).where(DeviceSoftware.workload_key == KEY))


def test_uninstall_clears_desired_and_orders_the_device_to_remove_it(client: TestClient, db_session: Session) -> None:
    d = _device(client, db_session)
    preview = client.get(f"{_url(d)}/uninstall-preview", headers=d.headers).json()
    assert [item["device_name"] for item in preview["devices"]] == ["kiosk"]
    assert preview["blocked_code"] is None

    response = _uninstall(d, delete_data=True)
    assert response.status_code == 202, response.text
    assert [item["device_name"] for item in response.json()["devices"]] == ["kiosk"]

    software = _software(d)
    assert software is not None and software.sync_status == "uninstalling" and software.desired_deployment_id is None
    # The device no longer gets the workload as desired software.
    assert client.get("/api/v1/agent/software", headers=d.agent).json() == []

    (action,) = d.collect()
    assert action["kind"] == "workload_uninstall" and action["workload_key"] == KEY
    assert action["delete_data"] is True and action["revision"] == software.desired_revision

    detail = client.get(_url(d), headers=d.headers).json()
    assert detail["uninstalled_at"] is not None
    assert detail["devices"][0]["uninstall_state"] == "sent"

    d.done(action["id"])
    assert _software(d) is None
    detail = client.get(_url(d), headers=d.headers).json()
    assert detail["devices"][0]["uninstall_state"] == "done"
    assert client.get(d.base, headers=d.headers).json() == []

    event = db_session.scalar(select(AuditEvent).where(AuditEvent.action == "deployment.uninstall"))
    assert event is not None and event.metadata_["delete_data"] is True


def test_a_failed_uninstall_shows_why_and_can_run_again(client: TestClient, db_session: Session) -> None:
    d = _device(client, db_session)
    assert _uninstall(d).status_code == 202
    (action,) = d.collect()
    response = client.post(
        "/api/v1/agent/actions/report",
        headers=d.agent,
        json={"results": [{"id": action["id"], "state": "failed", "error": "docker rm failed"}]},
    )
    assert response.json() == {"accepted": 1}
    software = _software(d)
    assert software is not None and software.sync_status == "failed"
    assert software.last_error == "Uninstall failed: docker rm failed"
    detail = client.get(_url(d), headers=d.headers).json()
    assert detail["devices"][0]["uninstall_error"] == "docker rm failed"

    again = _uninstall(d, delete_data=False)
    assert again.status_code == 202, again.text
    (retry,) = d.collect()
    assert retry["delete_data"] is False
    d.done(retry["id"])
    assert _software(d) is None


def test_only_owners_and_admins_uninstall_but_developers_roll_back(client: TestClient, db_session: Session) -> None:
    d = _device(client, db_session)
    for role in (OrganizationRole.VIEWER, OrganizationRole.OPERATOR, OrganizationRole.DEVELOPER):
        refused = _uninstall(d, headers=d.member(role))
        assert refused.status_code == 403, (role, refused.text)
    assert _software(d).sync_status == "in_sync"
    assert _uninstall(d, headers=d.member(OrganizationRole.ADMIN)).status_code == 202


def test_developers_may_roll_back(client: TestClient, db_session: Session) -> None:
    d = _device(client, db_session)
    v2 = _systemd_release(client, d.org.id, d.headers, "2.0.0")
    bad = _deploy(client, d.org.id, d.headers, v2, [d.reg["device_id"]])
    d.deployment = bad
    d.report(health="unhealthy", last_error="crash")
    developer = d.member(OrganizationRole.DEVELOPER)
    rolled = client.post(f"{_url(d, bad['id'])}/rollback", headers=developer)
    assert rolled.status_code == 201, rolled.text


def test_devices_that_moved_on_are_skipped(client: TestClient, db_session: Session) -> None:
    d = _device(client, db_session)
    v2 = _systemd_release(client, d.org.id, d.headers, "2.0.0")
    _deploy(client, d.org.id, d.headers, v2, [d.reg["device_id"]])

    preview = client.get(f"{_url(d)}/uninstall-preview", headers=d.headers).json()
    assert preview["devices"] == []
    assert preview["skipped"][0]["reason"] == "It runs another deployment of this software now."
    refused = _uninstall(d)
    assert refused.status_code == 409 and refused.json()["error"]["code"] == "nothing_to_uninstall"
    assert _software(d).desired_deployment_id is not None


def test_an_agent_that_cannot_uninstall_is_skipped(client: TestClient, db_session: Session) -> None:
    d = _device(client, db_session, kinds=KINDS)
    preview = client.get(f"{_url(d)}/uninstall-preview", headers=d.headers).json()
    assert preview["skipped"][0]["reason"].startswith("Its meteorcli cannot uninstall software")
    assert _uninstall(d).status_code == 409


def test_an_uninstalled_deployment_cannot_be_rolled_back_or_retried(client: TestClient, db_session: Session) -> None:
    d = _device(client, db_session)
    v2 = _systemd_release(client, d.org.id, d.headers, "2.0.0")
    second = _deploy(client, d.org.id, d.headers, v2, [d.reg["device_id"]])
    d.deployment = second
    d.report()
    assert _uninstall(d, deployment_id=second["id"]).status_code == 202
    rolled = client.post(f"{_url(d, second['id'])}/rollback", headers=d.headers)
    assert rolled.status_code == 409 and rolled.json()["error"]["code"] == "deployment_uninstalled"
    retried = client.post(f"{_url(d, second['id'])}/retry-failed", headers=d.headers)
    assert retried.status_code == 409 and retried.json()["error"]["code"] == "deployment_uninstalled"


def test_a_new_deploy_after_the_order_keeps_its_row(client: TestClient, db_session: Session) -> None:
    d = _device(client, db_session)
    assert _uninstall(d).status_code == 202
    (action,) = d.collect()
    v2 = _systemd_release(client, d.org.id, d.headers, "2.0.0")
    _deploy(client, d.org.id, d.headers, v2, [d.reg["device_id"]])
    d.done(action["id"])
    software = _software(d)
    assert software is not None and software.sync_status == "pending" and software.desired_deployment_id


def test_a_deploy_after_a_done_uninstall_gets_a_newer_revision_than_it_ended(
    client: TestClient, db_session: Session
) -> None:
    # The row is deleted when the uninstall is done, but the device ignores the revision the
    # uninstall ended and older ones: a new row must not start again at revision 1.
    d = _device(client, db_session)
    assert _uninstall(d).status_code == 202
    (action,) = d.collect()
    ended = action["revision"]
    assert ended >= 2
    d.done(action["id"])
    assert _software(d) is None

    v2 = _systemd_release(client, d.org.id, d.headers, "2.0.0")
    _deploy(client, d.org.id, d.headers, v2, [d.reg["device_id"]])
    (item,) = client.get("/api/v1/agent/software", headers=d.agent).json()
    assert item["revision"] > ended
    software = _software(d)
    assert software is not None and software.desired_revision == item["revision"]


def test_a_waiting_uninstall_does_not_expire_like_other_actions(client: TestClient, db_session: Session) -> None:
    d = _device(client, db_session)
    assert _uninstall(d).status_code == 202
    action = db_session.scalar(select(DeviceAction).where(DeviceAction.kind == "workload_uninstall"))
    assert action is not None and action.expires_at > datetime.now(UTC) + timedelta(days=30)
    # A second order replaces the waiting one instead of queueing another.
    assert _uninstall(d, delete_data=True).status_code == 202
    db_session.expire_all()
    rows = db_session.scalars(select(DeviceAction).where(DeviceAction.kind == "workload_uninstall")).all()
    assert sorted(row.state for row in rows) == ["failed", "pending"]
    assert [action["delete_data"] for action in d.collect()] == [True]


def test_an_in_progress_deployment_must_be_cancelled_first(client: TestClient, db_session: Session) -> None:
    d = _device(client, db_session)
    v2 = _systemd_release(client, d.org.id, d.headers, "2.0.0")
    running = _deploy(client, d.org.id, d.headers, v2, [d.reg["device_id"]])
    refused = _uninstall(d, deployment_id=running["id"])
    assert refused.status_code == 409 and refused.json()["error"]["code"] == "deployment_still_in_progress"


def test_an_os_update_cannot_be_uninstalled(client: TestClient, db_session: Session) -> None:
    d = _device(client, db_session)
    deployment = db_session.get(Deployment, d.deployment["id"])
    assert deployment is not None
    deployment.kind = "os_update"
    db_session.commit()
    preview = client.get(f"{_url(d)}/uninstall-preview", headers=d.headers).json()
    assert preview["blocked_code"] == "deployment_not_uninstallable"
    refused = _uninstall(d)
    assert refused.status_code == 409 and refused.json()["error"]["code"] == "deployment_not_uninstallable"


def test_another_deployments_uninstall_keeps_its_order(client: TestClient, db_session: Session) -> None:
    d = _device(client, db_session)
    first = d.deployment
    v2 = _systemd_release(client, d.org.id, d.headers, "2.0.0")
    second = _deploy(client, d.org.id, d.headers, v2, [d.reg["device_id"]])
    d.deployment = second
    d.report()
    assert _uninstall(d, deployment_id=second["id"]).status_code == 202

    # The older Deploy no longer owns the device's row, so it cannot replace that order or its data choice.
    preview = client.get(f"{_url(d, first['id'])}/uninstall-preview", headers=d.headers).json()
    assert preview["devices"] == []
    refused = _uninstall(d, deployment_id=first["id"], delete_data=True)
    assert refused.status_code == 409 and refused.json()["error"]["code"] == "nothing_to_uninstall"
    (action,) = d.collect()
    assert action["delete_data"] is False


def test_a_failed_uninstall_of_a_deploy_that_never_installed_can_run_again(
    client: TestClient, db_session: Session
) -> None:
    d = _device(client, db_session)
    first = d.deployment
    v2 = _systemd_release(client, d.org.id, d.headers, "2.0.0")
    second = _deploy(client, d.org.id, d.headers, v2, [d.reg["device_id"]])
    # The device keeps the first Deploy: the second one failed to install.
    d.heartbeat(
        software_report=[
            {
                "workload_key": KEY,
                "installed_deployment_id": first["id"],
                "installed_version": d.release["version"],
                "health": "healthy",
                "sync_status": "failed",
                "progress_percent": 0,
                "last_error": "download failed",
            }
        ]
    )
    ordered = _uninstall(d, deployment_id=second["id"])
    assert ordered.status_code == 202, ordered.text
    (action,) = d.collect()
    d.done(action["id"], state="failed")
    assert _software(d).sync_status == "failed"

    again = _uninstall(d, deployment_id=second["id"])
    assert again.status_code == 202, again.text
    (retry,) = d.collect()
    d.done(retry["id"])
    assert _software(d) is None


def test_uninstall_refuses_devices_the_operator_did_not_confirm(client: TestClient, db_session: Session) -> None:
    d = _device(client, db_session)
    # The preview the operator confirmed listed no such device: this one runs it now, so look again.
    stale = _uninstall(d, delete_data=True, device_ids=[])
    assert stale.status_code == 409, stale.text
    assert stale.json()["error"]["code"] == "uninstall_devices_changed"
    assert _software(d).sync_status != "uninstalling"
    assert d.collect() == []

    confirmed = _uninstall(d, delete_data=True, device_ids=[d.reg["device_id"]])
    assert confirmed.status_code == 202, confirmed.text


def test_a_report_without_revision_does_not_end_a_waiting_uninstall(client: TestClient, db_session: Session) -> None:
    d = _device(client, db_session)
    assert _uninstall(d).status_code == 202
    d.heartbeat(
        software_report=[
            {
                "workload_key": KEY,
                "installed_deployment_id": d.deployment["id"],
                "installed_version": d.release["version"],
                "health": "healthy",
                "sync_status": "in_sync",
            }
        ]
    )
    software = _software(d)
    assert software is not None and software.sync_status == "uninstalling" and software.health == "healthy"
