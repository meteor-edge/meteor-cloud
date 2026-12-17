"""Publishing an app on several devices at once: one address per device, from a {public_id} pattern."""

from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.endpoints.validation import render_device_hostname
from tests.conftest import app_address, device_public_id
from tests.test_deployment_rollback import _deploy, _systemd_release
from tests.test_deployments import _docker_web_release, _register_device, _report, _setup_release


def _deploy_many(client: TestClient, org_id, headers, artifact_id: str, device_ids: list[str], endpoint: dict):
    return client.post(
        f"/api/v1/organizations/{org_id}/deployments",
        headers=headers,
        json={"artifact_id": artifact_id, "target": {"device_ids": device_ids}, "endpoint": endpoint},
    )


def _endpoints(client: TestClient, org_id, headers) -> dict[str, str]:
    rows = client.get(f"/api/v1/organizations/{org_id}/endpoints", headers=headers).json()
    return {row["device_id"]: row["hostname"] for row in rows}


def test_public_id_placeholder() -> None:
    hostname = render_device_hostname("Shop-{public_id}.meteor-edge.com", device_public_id="k7m2x")
    assert hostname == "shop-k7m2x.meteor-edge.com"


def test_a_group_deploy_gives_each_device_its_own_address(client: TestClient, db_session: Session) -> None:
    org, headers, token, _ = _setup_release(client, db_session)
    a = _register_device(client, token, name="shop-a", mac="aa:bb:cc:2b:7e:0b")
    b = _register_device(client, token, name="shop-b", mac="aa:bb:cc:2b:7e:0c")
    release = _docker_web_release(client, org.id, headers, name="shop", ports=("8080:80",))
    pattern = "shop-{public_id}.meteor-edge.com"
    body = {"port": 8080, "hostname": pattern}

    preview = client.post(
        f"/api/v1/organizations/{org.id}/deployments/preview",
        headers=headers,
        json={
            "artifact_id": release["id"],
            "target": {"device_ids": [a["device_id"], b["device_id"]]},
            "endpoint": body,
        },
    )
    assert preview.status_code == 200, preview.text
    shown = {row["device_id"]: row["public_hostname"] for row in preview.json()["devices"]}
    assert shown == {
        a["device_id"]: app_address(db_session, "shop", a),
        b["device_id"]: app_address(db_session, "shop", b),
    }

    created = _deploy_many(client, org.id, headers, release["id"], [a["device_id"], b["device_id"]], body)
    assert created.status_code == 201, created.text
    assert _endpoints(client, org.id, headers) == shown


def test_several_devices_cannot_share_one_fixed_address(client: TestClient, db_session: Session) -> None:
    org, headers, token, _ = _setup_release(client, db_session)
    a = _register_device(client, token, name="fx-a", mac="aa:bb:cc:dd:71:01")
    b = _register_device(client, token, name="fx-b", mac="aa:bb:cc:dd:71:02")
    release = _docker_web_release(client, org.id, headers, name="shop", ports=("8080:80",))
    response = _deploy_many(
        client,
        org.id,
        headers,
        release["id"],
        [a["device_id"], b["device_id"]],
        {"port": 8080, "hostname": app_address(db_session, "shop", a)},
    )
    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "endpoint_hostname_not_unique"
    assert "{public_id}" in response.json()["error"]["message"]
    assert _endpoints(client, org.id, headers) == {}


def test_a_group_deploy_without_a_name_uses_each_devices_suggestion(client: TestClient, db_session: Session) -> None:
    org, headers, token, _ = _setup_release(client, db_session)
    a = _register_device(client, token, name="sg-a", mac="aa:bb:cc:dd:72:01")
    b = _register_device(client, token, name="sg-b", mac="aa:bb:cc:dd:72:02")
    release = _docker_web_release(client, org.id, headers, name="shop", ports=("8080:80",))
    created = _deploy_many(client, org.id, headers, release["id"], [a["device_id"], b["device_id"]], {"port": 8080})
    assert created.status_code == 201, created.text
    assert set(_endpoints(client, org.id, headers).values()) == {
        app_address(db_session, "shop", a),
        app_address(db_session, "shop", b),
    }


def test_a_group_deploy_without_a_name_keeps_addresses_in_use(client: TestClient, db_session: Session) -> None:
    org, headers, token, _ = _setup_release(client, db_session)
    a = _register_device(client, token, name="keep-a", mac="aa:bb:cc:dd:76:01")
    b = _register_device(client, token, name="keep-b", mac="aa:bb:cc:dd:76:02")
    release = _docker_web_release(client, org.id, headers, name="shop", ports=("8080:80",))
    chosen = app_address(db_session, "front", a)
    first = _deploy_many(
        client, org.id, headers, release["id"], [a["device_id"]], {"port": 8080, "hostname": chosen}
    )
    assert first.status_code == 201, first.text
    both = _deploy_many(client, org.id, headers, release["id"], [a["device_id"], b["device_id"]], {"port": 8080})
    assert both.status_code == 201, both.text
    assert _endpoints(client, org.id, headers) == {
        a["device_id"]: chosen,
        b["device_id"]: app_address(db_session, "shop", b),
    }


def test_publishing_a_port_the_container_does_not_map_says_how(client: TestClient, db_session: Session) -> None:
    org, headers, token, _ = _setup_release(client, db_session)
    a = _register_device(client, token, name="pm-a", mac="aa:bb:cc:dd:73:01")
    release = _docker_web_release(client, org.id, headers, name="shop", ports=("8080:80",))
    response = _deploy_many(client, org.id, headers, release["id"], [a["device_id"]], {"port": 80})
    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "endpoint_port_mismatch"
    assert "8080" in response.json()["error"]["message"]


def test_rollback_skips_earlier_deploys_that_failed(client: TestClient, db_session: Session) -> None:
    """v1 failed, then v2 went out: there is no earlier working version, so only Uninstall helps."""
    org, headers, token, v1 = _setup_release(client, db_session)
    device = _register_device(client, token, name="rb-failed-first", mac="aa:bb:cc:dd:74:01")
    attempt = _deploy(client, org.id, headers, v1, [device["device_id"]])
    item = {
        "workload_key": "camera-agent.service",
        "installed_deployment_id": None,
        "installed_version": None,
        "health": "unhealthy",
        "sync_status": "failed",
        "progress_percent": 0,
        "last_error": "crash",
    }
    client.post(
        "/api/v1/agent/heartbeat",
        headers={"Authorization": f"Bearer {device['device_token']}"},
        json={"software_report": [item]},
    )
    shown = client.get(f"/api/v1/organizations/{org.id}/deployments/{attempt['id']}", headers=headers).json()
    assert shown["devices"][0]["status"] == "failed"

    v2 = _systemd_release(client, org.id, headers, "2.0.0")
    second = _deploy(client, org.id, headers, v2, [device["device_id"]])
    assert second["has_previous"] is False
    _report(client, device, v2, health="unhealthy", last_error="crash")
    rolled = client.post(f"/api/v1/organizations/{org.id}/deployments/{second['id']}/rollback", headers=headers)
    assert rolled.status_code == 422, rolled.text
    assert "Uninstall" in rolled.json()["error"]["message"]

    # v2 did install, so v3 can go back to it.
    v3 = _systemd_release(client, org.id, headers, "3.0.0")
    third = _deploy(client, org.id, headers, v3, [device["device_id"]])
    assert third["has_previous"] is True


def test_reinstalling_the_same_version_has_nothing_to_roll_back_to(client: TestClient, db_session: Session) -> None:
    org, headers, token, v1 = _setup_release(client, db_session)
    device = _register_device(client, token, name="rb-same", mac="aa:bb:cc:dd:75:01")
    _deploy(client, org.id, headers, v1, [device["device_id"]])
    _report(client, device, v1, health="healthy")
    again = client.post(
        f"/api/v1/organizations/{org.id}/deployments",
        headers=headers,
        json={"artifact_id": v1["id"], "target": {"device_ids": [device["device_id"]]}, "force": True},
    )
    assert again.status_code == 201, again.text
    assert again.json()["has_previous"] is False


def test_hostname_suggestion_without_a_device(client: TestClient, db_session: Session) -> None:
    org, headers, _, _ = _setup_release(client, db_session)
    response = client.get(
        f"/api/v1/organizations/{org.id}/endpoints/hostname-suggestion", headers=headers, params={"app": "shop"}
    )
    assert response.status_code == 200, response.text
    assert response.json() == {
        "apps_domain": "meteor-edge.com",
        "name": "shop",
        "hostname": "",
        "available": False,
        "device_public_id": None,
    }


def test_hostname_suggestion_gives_the_device_public_id(client: TestClient, db_session: Session) -> None:
    org, headers, token, _ = _setup_release(client, db_session)
    device = _register_device(client, token, name="public-id", mac="dc:a6:32:2b:7e:0b")
    response = client.get(
        f"/api/v1/organizations/{org.id}/endpoints/hostname-suggestion",
        headers=headers,
        params={"app": "shop", "device_id": device["device_id"]},
    )
    assert response.status_code == 200, response.text
    assert response.json()["device_public_id"] == device_public_id(db_session, device)
    check = client.get(
        f"/api/v1/organizations/{org.id}/endpoints/hostname-check",
        headers=headers,
        params={"device_id": device["device_id"], "hostname": app_address(db_session, "shop", device)},
    )
    assert check.json()["available"] is True
