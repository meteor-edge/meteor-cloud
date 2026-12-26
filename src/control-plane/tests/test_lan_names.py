"""Local names of devices: meteor-<public ID>.local and the LAN lookup zone for lan-dns."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.devices import agent_router
from app.devices.lan_names import lan_address, lan_dns_name
from app.devices.models import Device
from tests.test_deployments import _register_device, _setup_release

INTERNAL = {"X-Data-Plane-Internal-Token": get_settings().data_plane_internal_token}


@pytest.mark.parametrize(
    ("value", "want"),
    [
        ("192.168.1.40", "192.168.1.40"),
        ("10.0.0.7", "10.0.0.7"),
        ("172.20.1.1", "172.20.1.1"),
        ("100.64.3.2", "100.64.3.2"),
        (" 192.168.1.40 ", "192.168.1.40"),
        ("8.8.8.8", None),
        ("172.32.0.1", None),
        ("127.0.0.1", None),
        ("169.254.1.2", None),
        ("fd00::1", None),
        ("not-an-ip", None),
        ("", None),
        (None, None),
    ],
)
def test_only_private_ipv4_addresses_are_published(value: str | None, want: str | None) -> None:
    assert lan_address(value) == want


def test_lan_dns_name_follows_the_zone() -> None:
    assert lan_dns_name("k7m2x", "") is None
    assert lan_dns_name("k7m2x", " LAN.Example.com. ") == "k7m2x.lan.example.com"


def test_heartbeat_answer_carries_the_public_id_and_the_console_shows_the_names(
    client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    org, headers, token, _ = _setup_release(client, db_session)
    reg = _register_device(client, token, name="gw", mac="aa:bb:cc:dd:ee:01")
    answer = client.post(
        "/api/v1/agent/heartbeat",
        headers={"Authorization": f"Bearer {reg['device_token']}"},
        json={"local_ip": "192.168.1.40"},
    )
    assert answer.status_code == 200, answer.text
    public_id = answer.json()["public_id"]
    assert public_id and public_id.isalnum()

    url = f"/api/v1/organizations/{org.id}/devices/{reg['device_id']}"
    device = client.get(url, headers=headers).json()
    assert device["local_name"] == f"meteor-{public_id}.local"
    assert device["lan_dns_name"] is None  # LAN_DNS_ZONE not set

    monkeypatch.setattr(get_settings(), "lan_dns_zone", "lan.example.com")
    device = client.get(url, headers=headers).json()
    assert device["lan_dns_name"] == f"{public_id}.lan.example.com"


def test_lan_names_lists_recent_devices_with_a_private_address(
    client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert client.get("/internal/data-plane/lan-names").status_code == 401
    org, _, _, _ = _setup_release(client, db_session)
    now = datetime.now(UTC)

    def device(name: str, **fields) -> Device:
        seen = {"credential_hash": name.ljust(64, "x"), "last_seen_at": now}
        return Device(organization_id=org.id, name=name, **{**seen, **fields})

    lan = device("lan", local_ip="192.168.1.40")
    public = device("public", local_ip="203.0.113.9")
    old = device("old", local_ip="10.0.0.9", last_seen_at=now - timedelta(days=30))
    disabled = device("disabled", local_ip="10.0.0.8", is_enabled=False)
    pending = Device(organization_id=org.id, name="pending", local_ip="10.0.0.7", last_seen_at=now)
    no_ip = device("no-ip")
    db_session.add_all([lan, public, old, disabled, pending, no_ip])
    db_session.commit()

    off = client.get("/internal/data-plane/lan-names", headers=INTERNAL).json()
    assert off["zone"] == "" and off["records"] == []

    monkeypatch.setattr(get_settings(), "lan_dns_zone", "LAN.example.com.")
    response = client.get("/internal/data-plane/lan-names", headers=INTERNAL)
    assert response.status_code == 200
    body = response.json()
    assert body["zone"] == "lan.example.com"
    assert body["records"] == [{"public_id": lan.public_id, "ipv4": "192.168.1.40"}]
    assert response.headers["ETag"] == f'"{body["version"]}"'
    assert body["version"] != off["version"]

    same = client.get("/internal/data-plane/lan-names", headers={**INTERNAL, "If-None-Match": f'"{body["version"]}"'})
    assert same.status_code == 304

    lan.local_ip = "192.168.1.41"
    db_session.commit()
    moved = client.get("/internal/data-plane/lan-names", headers=INTERNAL).json()
    assert moved["version"] != body["version"]
    assert moved["records"] == [{"public_id": lan.public_id, "ipv4": "192.168.1.41"}]


def test_a_heartbeat_without_a_lan_address_forgets_the_old_one(
    client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, _, token, _ = _setup_release(client, db_session)
    reg = _register_device(client, token, name="gw", mac="aa:bb:cc:dd:ee:02")
    auth = {"Authorization": f"Bearer {reg['device_token']}"}

    def local_ip() -> str | None:
        db_session.expire_all()
        return db_session.get(Device, reg["device_id"]).local_ip

    assert client.post("/api/v1/agent/heartbeat", headers=auth, json={"local_ip": "192.168.1.40"}).status_code == 200
    assert local_ip() == "192.168.1.40"
    # A progress-only heartbeat (no inventory) keeps it.
    assert client.post("/api/v1/agent/heartbeat", headers=auth, json={"software_report": []}).status_code == 200
    assert local_ip() == "192.168.1.40"
    # A value that is not an IP keeps it too.
    assert client.post("/api/v1/agent/heartbeat", headers=auth, json={"local_ip": "not-an-ip"}).status_code == 200
    assert local_ip() == "192.168.1.40"
    # The agent reports no LAN address: it is cleared.
    # Not even the address the request came from replaces it.
    monkeypatch.setattr(agent_router, "_observed_lan_ip", lambda request: "10.0.0.5")
    assert client.post("/api/v1/agent/heartbeat", headers=auth, json={"local_ip": None}).status_code == 200
    assert local_ip() is None
    assert client.post("/api/v1/agent/heartbeat", headers=auth, json={}).status_code == 200
    assert local_ip() == "10.0.0.5"


def test_the_zone_must_fit_a_dns_name() -> None:
    def zone(value: str) -> str:
        return Settings(LAN_DNS_ZONE=value).lan_dns_zone

    assert zone("") == ""
    assert zone(" LAN.Example.com. ") == "lan.example.com"
    assert len(zone(".".join(["a" * 58] * 4))) == 235
    for bad in ("a" * 64 + ".com", ".".join(["a" * 59] * 4), "lan..com", "lan example.com"):
        with pytest.raises(ValidationError):
            zone(bad)
