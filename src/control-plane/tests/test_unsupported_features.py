"""Boards the platform is not tested on never break the API: junk is cleaned, features are refused with a 409."""

from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.devices.capabilities import normalize_capabilities, unsupported_reason
from tests.test_deployments import _register_device, _setup_release


def _device(client: TestClient, db_session: Session):
    org, headers, token, _release = _setup_release(client, db_session)
    registered = _register_device(client, token, name="board", mac="aa:bb:cc:dd:20:01")
    agent = {"Authorization": f"Bearer {registered['device_token']}"}
    detail = f"/api/v1/organizations/{org.id}/devices/{registered['device_id']}"
    return headers, agent, detail, token


def test_board_and_unsupported_are_cleaned_never_refused() -> None:
    raw = {
        "board": "jetson",
        "unsupported": {
            "gpu": "GPU readings are not supported yet.",
            "temperature": "x" * 500,
            "blank": "   ",
            "number": 5,
            **{f"z{index:02}": "reason" for index in range(40)},
        },
    }
    clean = normalize_capabilities(raw)
    assert clean["board"] == "jetson"
    assert len(clean["unsupported"]) == 32
    assert clean["unsupported"]["gpu"] == "GPU readings are not supported yet."
    assert "blank" not in clean["unsupported"] and "number" not in clean["unsupported"]
    assert len(clean["unsupported"]["temperature"]) == 200

    junk = normalize_capabilities({"board": 7, "unsupported": ["temperature"]})
    assert "board" not in junk and "unsupported" not in junk
    assert normalize_capabilities({"board": "b" * 100}) == {}


def test_unknown_means_allowed() -> None:
    assert unsupported_reason(None, "gpu") is None
    assert unsupported_reason({}, "gpu") is None  # older agent: reports nothing
    assert unsupported_reason({"unsupported": {}}, "gpu") is None
    assert unsupported_reason({"unsupported": {"gpu": "Not yet."}}, "gpu") == "Not yet."


def test_heartbeat_with_junk_and_odd_inventory_still_succeeds(client: TestClient, db_session: Session) -> None:
    headers, agent, detail, _token = _device(client, db_session)
    body = {
        "hostname": "edge\x00-1",
        "hardware_model": "Raspberry Pi 5 Model B Rev 1.0\x00" + "x" * 400,
        "cpu_model": "\u00e9\u4e2d\U0001f680 ARM",
        "os_name": "   ",
        "architecture": "aarch64" * 20,
        "agent_version": "0.9.9-very-long-prerelease-build-tag",
        "serial_number": None,
        "mac_addresses": ["aa:bb:cc:dd:20:01\x00"],
        "metrics": {"note\x00": "a\x00b"},
        "capabilities": {
            "board": ["not", "a", "string"],
            "unsupported": {"temperature": "No temperature sensor found\x00 on this device."},
            "modules": "junk",
            "actions": {"also": "junk"},
        },
    }
    response = client.post("/api/v1/agent/heartbeat", headers=agent, json=body)
    assert response.status_code == 200, response.text
    device = client.get(detail, headers=headers).json()
    assert device["hostname"] == "edge-1"
    assert device["hardware_model"].startswith("Raspberry Pi 5 Model B Rev 1.0x")
    assert len(device["hardware_model"]) == 255
    assert device["cpu_model"] == "\u00e9\u4e2d\U0001f680 ARM"
    capabilities = device["metadata"]["capabilities"]
    assert "board" not in capabilities and "modules" not in capabilities and "actions" not in capabilities
    assert capabilities["unsupported"] == {"temperature": "No temperature sensor found on this device."}


def test_registration_accepts_odd_inventory(client: TestClient, db_session: Session) -> None:
    _headers, _agent, _detail, token = _device(client, db_session)
    response = client.post(
        "/api/v1/agent/register",
        json={
            "token": token,
            "mac_addresses": ["aa:bb:cc:dd:20:02"],
            "hardware_model": "\x00" * 3,
            "kernel_version": "6" * 1000,
            "metadata": {"k\x00": ["v\x00"]},
        },
    )
    assert response.status_code == 201, response.text


def test_wifi_change_on_a_device_without_wifi_is_a_409_with_the_reason(
    client: TestClient, db_session: Session
) -> None:
    headers, agent, detail, _token = _device(client, db_session)
    url = f"{detail}/wifi/networks"
    network = {"ssid": "Office", "password": "correct-horse-battery"}

    # Nothing reported yet (an older agent): allowed.
    assert client.put(url, headers=headers, json=network).status_code == 200

    reason = "NetworkManager is not installed on this device."
    reported = client.post(
        "/api/v1/agent/network/wifi/report",
        headers=agent,
        json={"status": {"supported": False, "unsupported_reason": reason}},
    )
    assert reported.status_code == 200, reported.text
    refused = client.put(url, headers=headers, json={**network, "ssid": "Shop"})
    assert refused.status_code == 409
    error = refused.json()["error"]
    assert (error["code"], error["message"]) == ("device_feature_unsupported", reason)


def test_an_old_wifi_unsupported_report_does_not_refuse(client: TestClient, db_session: Session) -> None:
    from datetime import UTC, datetime, timedelta

    from app.network.models import DeviceWifiStatus

    headers, agent, detail, _token = _device(client, db_session)
    client.post(
        "/api/v1/agent/network/wifi/report",
        headers=agent,
        json={"status": {"supported": False, "unsupported_reason": "No Wi-Fi adapter."}},
    )
    status = db_session.query(DeviceWifiStatus).one()
    status.reported_at = datetime.now(UTC) - timedelta(hours=1)
    db_session.commit()
    response = client.put(
        f"{detail}/wifi/networks", headers=headers, json={"ssid": "Office", "password": "correct-horse-battery"}
    )
    assert response.status_code == 200, response.text


def test_an_overlong_serial_is_dropped_not_cut() -> None:
    """Enrollment matches by serial: two long serials cut to one prefix must not collide."""
    from app.devices.schemas import AgentEnrollRequest, AgentHeartbeatRequest, AgentRegisterRequest

    for model, extra in (
        (AgentRegisterRequest, {"token": "t"}),
        (AgentHeartbeatRequest, {}),
        (AgentEnrollRequest, {}),
    ):
        fields = model.model_fields
        required = {name: "x" for name, field in fields.items() if field.is_required() and name not in extra}
        long_serial = model.model_validate({**required, **extra, "serial_number": "S" * 256})
        assert long_serial.serial_number is None, model.__name__
        ok = model.model_validate({**required, **extra, "serial_number": " ab\x00c "})
        assert ok.serial_number == "abc", model.__name__
