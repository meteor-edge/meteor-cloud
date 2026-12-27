"""Dry runs: a Deploy preview and a rollback preview write nothing (issue #165, PR E)."""

from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.deployments.models import Deployment
from tests.test_deployment_rollback import _deploy, _deploy_with, _systemd_release
from tests.test_deployments import _docker_web_release, _register_device, _report, _setup_release


def _preview(client: TestClient, org_id, headers, body: dict):
    return client.post(f"/api/v1/organizations/{org_id}/deployments/preview", headers=headers, json=body)


def _deployments(db_session: Session) -> int:
    db_session.expire_all()
    return db_session.scalar(select(func.count()).select_from(Deployment))


def test_preview_shows_settings_and_what_each_device_does(client: TestClient, db_session: Session) -> None:
    org, headers, token, v1 = _setup_release(client, db_session)  # camera-agent 1.2.0, systemd
    fresh = _register_device(client, token, name="pv-fresh", mac="aa:bb:cc:dd:60:01")
    current = _register_device(client, token, name="pv-current", mac="aa:bb:cc:dd:60:02")
    _deploy(client, org.id, headers, v1, [current["device_id"]])
    _report(client, current, v1, health="healthy")
    before = _deployments(db_session)

    body = {"artifact_id": v1["id"], "target": {"device_ids": [fresh["device_id"], current["device_id"]]}}
    response = _preview(client, org.id, headers, body)
    assert response.status_code == 200, response.text
    preview = response.json()
    assert preview["workload_key"] == "camera-agent.service" and preview["kind"] == "systemd"
    assert preview["spec"]["unit_name"] == "camera-agent.service"
    rows = {row["device_name"]: row for row in preview["devices"]}
    assert rows["pv-fresh"]["action"] == "install" and rows["pv-fresh"]["current"] is None
    assert rows["pv-current"]["action"] == "skip" and "Already installed" in rows["pv-current"]["reason"]
    assert (rows["pv-current"]["current"]["name"], rows["pv-current"]["current"]["version"]) == (
        "camera-agent",
        "1.2.0",
    )
    assert preview["counts"] == {"install": 1, "skip": 1, "total": 2}
    assert _deployments(db_session) == before

    # A newer version shows where each device comes from; force reinstalls the current one.
    v2 = _systemd_release(client, org.id, headers, "2.0.0")
    upgrade = _preview(client, org.id, headers, {**body, "artifact_id": v2["id"]}).json()
    assert upgrade["counts"]["install"] == 2
    forced = _preview(client, org.id, headers, {**body, "force": True}).json()
    assert forced["counts"]["install"] == 2


def test_preview_returns_the_errors_create_would(client: TestClient, db_session: Session) -> None:
    org, headers, token, _ = _setup_release(client, db_session)
    device = _register_device(client, token, name="pv-err", mac="aa:bb:cc:dd:60:03")
    web = _docker_web_release(client, org.id, headers, name="web")
    target = {"device_ids": [device["device_id"]]}

    refused = _preview(
        client, org.id, headers, {"artifact_id": web["id"], "target": target, "overrides": {"image": "x"}}
    )
    assert refused.status_code == 422 and refused.json()["error"]["code"] == "override_not_allowed"

    # Overrides show up in the settings devices would get.
    ok = _preview(
        client, org.id, headers, {"artifact_id": web["id"], "target": target, "overrides": {"env": {"A": "1"}}}
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["spec"]["env"] == {"A": "1"} and ok.json()["overrides"] == {"env": {"A": "1"}}


def test_preview_needs_deployment_create(client: TestClient, db_session: Session) -> None:
    from app.tenancy.models import OrganizationRole
    from tests.conftest import add_member, auth_header, create_user

    org, headers, token, v1 = _setup_release(client, db_session)
    device = _register_device(client, token, name="pv-auth", mac="aa:bb:cc:dd:60:04")
    viewer = create_user(db_session, email="viewer@example.com")
    add_member(db_session, org, viewer, OrganizationRole.VIEWER)
    response = _preview(
        client,
        org.id,
        auth_header(client, "viewer@example.com"),
        {"artifact_id": v1["id"], "target": {"device_ids": [device["device_id"]]}},
    )
    assert response.status_code == 403


def test_rollback_preview_groups_devices_and_says_when_it_is_blocked(client: TestClient, db_session: Session) -> None:
    org, headers, token, v1 = _setup_release(client, db_session)
    a, b = (
        _register_device(client, token, name=f"rp-{name}", mac=f"aa:bb:cc:dd:61:0{index}")
        for index, name in enumerate("ab")
    )
    v2 = _systemd_release(client, org.id, headers, "2.0.0")
    first = _deploy(client, org.id, headers, v1, [a["device_id"]])
    bad = _deploy(client, org.id, headers, v2, [a["device_id"], b["device_id"]])
    url = f"/api/v1/organizations/{org.id}/deployments/{bad['id']}/rollback-preview"

    # Still in progress: the preview lists the groups and why it cannot run yet.
    early = client.get(url, headers=headers).json()
    assert early["blocked_code"] == "deployment_still_in_progress"

    for reg in (a, b):
        _report(client, reg, v2, health="unhealthy", last_error="crash")
    preview = client.get(url, headers=headers).json()
    assert preview["blocked_code"] is None
    (group,) = preview["groups"]
    assert group["previous_deployment_id"] == first["id"]
    assert (group["artifact"]["name"], group["artifact"]["version"]) == ("camera-agent", "1.2.0")
    assert group["device_names"] == ["rp-a"]
    assert [item["device_name"] for item in preview["skipped"]] == ["rp-b"]

    # The first install has nothing to go back to.
    first_preview = client.get(
        f"/api/v1/organizations/{org.id}/deployments/{first['id']}/rollback-preview", headers=headers
    ).json()
    assert first_preview["groups"] == [] and first_preview["blocked_code"] in {
        "no_previous_deployment",
        "deployment_still_in_progress",
    }

    assert (
        client.post(f"/api/v1/organizations/{org.id}/deployments/{bad['id']}/rollback", headers=headers).status_code
        == 201
    )
    shown = client.get(f"/api/v1/organizations/{org.id}/deployments/{bad['id']}", headers=headers).json()
    assert shown["rolled_back"] is True
    listed = client.get(f"/api/v1/organizations/{org.id}/deployments", headers=headers).json()["items"]
    assert {item["id"]: item["rolled_back"] for item in listed}[bad["id"]] is True


def test_deploy_again_reuses_stored_secrets(client: TestClient, db_session: Session) -> None:
    from app.core.config import get_settings
    from app.deployments.secrets import DeploymentSecrets

    org, headers, token, _ = _setup_release(client, db_session)
    device = _register_device(client, token, name="pv-secret", mac="aa:bb:cc:dd:60:05")
    web = _docker_web_release(client, org.id, headers, name="web")
    first = _deploy_with(client, org.id, headers, web, device, secrets={"TOKEN": "s3cret"}, force=True)
    assert first["secret_names"] == ["TOKEN"]

    again = _deploy_with(
        client, org.id, headers, web, device, secrets_from_deployment_id=first["id"], secrets={"EXTRA": "x"}, force=True
    )
    assert again["secret_names"] == ["EXTRA", "TOKEN"]
    db_session.expire_all()
    values = DeploymentSecrets(db_session, get_settings()).values(again["id"])
    assert values == {"TOKEN": "s3cret", "EXTRA": "x"}
    assert "s3cret" not in str(again)

    without = _deploy_with(
        client, org.id, headers, web, device, secrets_from_deployment_id=again["id"], drop_secrets=["TOKEN"], force=True
    )
    assert without["secret_names"] == ["EXTRA"]
