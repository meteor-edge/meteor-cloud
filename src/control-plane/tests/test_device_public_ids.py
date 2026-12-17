"""Short public IDs: one per device, kept on re-registration, never used twice."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.devices import public_ids
from app.devices.models import Device, DevicePublicId
from tests.conftest import app_address, create_org_with_owner, create_user, device_public_id
from tests.test_deployments import _register_device, _setup_release


def test_public_id_format() -> None:
    public_id = public_ids.random_public_id(5)
    assert len(public_id) == 5
    assert set(public_id) <= set(public_ids.PUBLIC_ID_ALPHABET)
    assert not set("aeiou01l") & set(public_ids.PUBLIC_ID_ALPHABET)


def test_devices_get_a_public_id_that_the_api_shows(client: TestClient, db_session: Session) -> None:
    org, headers, token, _release = _setup_release(client, db_session)
    a = _register_device(client, token, name="a", mac="aa:bb:cc:dd:30:01")
    b = _register_device(client, token, name="b", mac="aa:bb:cc:dd:30:02")
    base = f"/api/v1/organizations/{org.id}/devices"
    shown = [client.get(f"{base}/{device['device_id']}", headers=headers).json()["public_id"] for device in (a, b)]
    assert shown == [device_public_id(db_session, a), device_public_id(db_session, b)]
    assert shown[0] != shown[1]
    # Renaming the device leaves its public_id, and so its addresses, alone.
    renamed = client.patch(f"{base}/{a['device_id']}", headers=headers, json={"name": "Lobby"})
    assert renamed.json()["public_id"] == shown[0]


def test_a_deleted_devices_public_id_is_never_issued_again(
    client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    org, headers, token, _release = _setup_release(client, db_session)
    device = _register_device(client, token, name="a", mac="aa:bb:cc:dd:30:03")
    old = device_public_id(db_session, device)
    deleted = client.delete(f"/api/v1/organizations/{org.id}/devices/{device['device_id']}", headers=headers)
    assert deleted.status_code == 204, deleted.text
    draws = iter([old, old, "zzzzz"])
    monkeypatch.setattr(public_ids, "random_public_id", lambda _length: next(draws))
    again = _register_device(client, token, name="a", mac="aa:bb:cc:dd:30:03")
    assert device_public_id(db_session, again) == "zzzzz"


def test_public_ids_get_longer_when_the_short_ones_run_out(
    client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    org, headers, token, _release = _setup_release(client, db_session)
    # One character left to choose from: a single ID per length.
    monkeypatch.setattr(public_ids, "PUBLIC_ID_ALPHABET", "z")
    devices = [_register_device(client, token, name=f"d{n}", mac=f"aa:bb:cc:dd:31:0{n}") for n in range(3)]
    assert [device_public_id(db_session, device) for device in devices] == ["zzzzz", "zzzzzz", "zzzzzzz"]
    # Each length gives working addresses, and a device cannot use one of another length.
    base = f"/api/v1/organizations/{org.id}/endpoints"
    for device in devices:
        body = {"device_id": device["device_id"], "hostname": app_address(db_session, "shop", device), "port": 80}
        created = client.post(base, headers=headers, json=body)
        assert created.status_code == 201, created.text
    body = {"device_id": devices[1]["device_id"], "port": 81}
    for other in (devices[0], devices[2]):
        wrong = client.post(base, headers=headers, json={**body, "hostname": app_address(db_session, "x", other)})
        assert wrong.status_code == 422, wrong.text


def test_several_devices_added_at_once_and_public_ids_outlive_the_organization(db_session: Session) -> None:
    org, _ = create_org_with_owner(db_session, create_user(db_session, email="many@example.com"), slug="many")
    db_session.add_all([Device(organization_id=org.id, name=f"d{n}") for n in range(20)])
    db_session.commit()
    issued = set(db_session.scalars(select(Device.public_id)))
    assert len(issued) == 20
    db_session.delete(org)
    db_session.commit()
    assert db_session.scalars(select(Device)).all() == []
    assert set(db_session.scalars(select(DevicePublicId.public_id))) == issued
