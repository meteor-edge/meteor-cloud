"""Public app addresses: <name>-<public ID>.<domain> suggestions, rules and availability."""

from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.exceptions import ValidationAppError
from app.endpoints.models import ApplicationEndpoint
from app.endpoints.validation import (
    HostnameRejected,
    app_hostname,
    app_name_label,
    tls_domain,
    validate_hostname,
)
from tests.conftest import app_address, auth_header, create_org_with_owner, create_user, device_public_id
from tests.test_deployments import _docker_web_release, _register_device, _setup_release

DOMAIN = "meteor-edge.com"
PUBLIC_ID = "k7m2x"


def test_app_name_in_an_address() -> None:
    assert app_name_label("team/Web Shop") == "web-shop"
    assert app_name_label("!!") == "app"
    assert app_name_label("shop", 2) == "shop-2"
    # A long name is cut so that a longer public ID still fits in the same DNS label.
    assert app_name_label("x" * 80) == "x" * 50
    assert app_name_label("x" * 80, 12) == f"{'x' * 47}-12"
    longest = app_hostname("x" * 50, device_public_id=PUBLIC_ID, apps_base_domain=DOMAIN)
    assert longest == f"{'x' * 50}-{PUBLIC_ID}.{DOMAIN}"
    assert validate_hostname(longest, apps_base_domain=DOMAIN, device_public_id=PUBLIC_ID) == longest


@pytest.mark.parametrize(
    ("hostname", "reason"),
    [
        (f"shop-{PUBLIC_ID}.{DOMAIN}", "available"),
        (f"My-Shop-{PUBLIC_ID}.{DOMAIN}.", "available"),
        # Every address carries its device's public ID, after a name.
        (f"shop.{DOMAIN}", "no_device"),
        (f"shop-2b7e0b.{DOMAIN}", "no_device"),
        (f"shop{PUBLIC_ID}.{DOMAIN}", "no_device"),
        (f"{PUBLIC_ID}.{DOMAIN}", "no_device"),
        (f"{PUBLIC_ID}-shop.{DOMAIN}", "no_device"),
        # No organization or device parts.
        (f"shop-{PUBLIC_ID}.acme.{DOMAIN}", "invalid"),
        (f"shop.kiosk-12.acme.{DOMAIN}", "invalid"),
        (f"www.{DOMAIN}", "reserved"),
        (f"my.{DOMAIN}", "reserved"),
        (f"host-{PUBLIC_ID}.{DOMAIN}", "reserved"),
        (f"shop-{PUBLIC_ID}.example.com", "invalid"),
        (f"-{PUBLIC_ID}.{DOMAIN}", "invalid"),
        (f"shop--{PUBLIC_ID}.{DOMAIN}", "invalid"),
        (f"sh_op-{PUBLIC_ID}.{DOMAIN}", "invalid"),
        (f"xn--shop-{PUBLIC_ID}.{DOMAIN}", "invalid"),
        (f"shop\n-{PUBLIC_ID}.{DOMAIN}", "invalid"),
        (f"{'a' * 51}-{PUBLIC_ID}.{DOMAIN}", "invalid"),
        (DOMAIN, "invalid"),
    ],
)
def test_hostname_rules(hostname: str, reason: str) -> None:
    def result() -> str:
        try:
            validate_hostname(
                hostname,
                apps_base_domain=DOMAIN,
                device_public_id=PUBLIC_ID,
                reserved=frozenset({"my", f"host-{PUBLIC_ID}"}),
            )
        except HostnameRejected as exc:
            # The message shows a name that would work on this device.
            assert exc.reason != "no_device" or f"-{PUBLIC_ID}.{DOMAIN}" in exc.message
            return exc.reason
        return "available"

    assert result() == reason


def test_rejections_are_validation_errors() -> None:
    with pytest.raises(ValidationAppError):
        validate_hostname(f"www.{DOMAIN}", apps_base_domain=DOMAIN, device_public_id=PUBLIC_ID)


def test_address_longer_than_dns_allows_is_rejected() -> None:
    domain = ".".join(["x" * 63] * 3) + f".{DOMAIN}"
    with pytest.raises(HostnameRejected) as rejected:
        validate_hostname(f"{'a' * 57}-{PUBLIC_ID}.{domain}", apps_base_domain=domain, device_public_id=PUBLIC_ID)
    assert rejected.value.reason == "invalid"
    assert "253" in rejected.value.message


def test_one_certificate_for_all_apps_and_older_addresses_keep_theirs() -> None:
    assert tls_domain(f"shop-{PUBLIC_ID}.{DOMAIN}") == f"*.{DOMAIN}"
    assert tls_domain(f"shop.acme.{DOMAIN}") == f"*.acme.{DOMAIN}"
    assert tls_domain(f"shop.kiosk.acme.{DOMAIN}") == f"*.kiosk.acme.{DOMAIN}"


def test_suggestion_check_and_create(client: TestClient, db_session: Session) -> None:
    org, headers, token, _release = _setup_release(client, db_session)
    device = _register_device(client, token, name="Kiosk 12", mac="aa:bb:cc:dd:10:01")
    base = f"/api/v1/organizations/{org.id}/endpoints"

    def suggest(app: str) -> dict:
        response = client.get(
            f"{base}/hostname-suggestion", headers=headers, params={"device_id": device["device_id"], "app": app}
        )
        assert response.status_code == 200, response.text
        return response.json()

    expected = app_address(db_session, "web-shop", device)
    assert suggest("Web Shop") == {
        "apps_domain": DOMAIN,
        "name": "web-shop",
        "hostname": expected,
        "available": True,
        "device_public_id": device_public_id(db_session, device),
    }

    def check(hostname: str, **params: str) -> dict:
        response = client.get(
            f"{base}/hostname-check",
            headers=headers,
            params={"device_id": device["device_id"], "hostname": hostname, **params},
        )
        assert response.status_code == 200, response.text
        return response.json()

    assert check(expected)["available"] is True
    assert check(f"shop.{DOMAIN}")["reason"] == "no_device"
    assert check(f"shop-dd1001.{DOMAIN}")["reason"] == "no_device"  # The end of its MAC.
    assert check(f"shop.kiosk-12.{org.slug}.{DOMAIN}")["reason"] == "invalid"
    assert check(f"www.{DOMAIN}")["reason"] == "reserved"

    body = {"device_id": device["device_id"], "port": 80}
    created = client.post(base, headers=headers, json={**body, "hostname": expected})
    assert created.status_code == 201, created.text
    refused = client.post(base, headers=headers, json={**body, "hostname": f"shop.{DOMAIN}", "port": 8081})
    assert refused.status_code == 422

    assert check(expected) == {
        "hostname": expected,
        "available": False,
        "reason": "taken",
        "message": "This address is already in use.",
    }
    # Renaming an endpoint to its own address is not a conflict.
    assert check(expected, endpoint_id=created.json()["id"])["available"] is True
    # The next suggestion for the same app on this device skips the taken address.
    assert suggest("Web Shop")["hostname"] == app_address(db_session, "web-shop-2", device)


def test_suggestion_skips_a_reserved_address(
    client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    org, headers, token, _release = _setup_release(client, db_session)
    device = _register_device(client, token, name="pi", mac="aa:bb:cc:dd:10:0b")
    reserved = app_address(db_session, "host", device).split(".", 1)[0]
    monkeypatch.setattr(get_settings(), "apps_reserved_names", reserved)
    suggestion = client.get(
        f"/api/v1/organizations/{org.id}/endpoints/hostname-suggestion",
        headers=headers,
        params={"device_id": device["device_id"], "app": "host"},
    ).json()
    assert suggestion["hostname"] == app_address(db_session, "host-2", device)
    assert suggestion["available"] is True


def test_numbered_suggestion_of_a_long_name_keeps_the_number(client: TestClient, db_session: Session) -> None:
    org, headers, token, _release = _setup_release(client, db_session)
    device = _register_device(client, token, name="pi", mac="aa:bb:cc:dd:10:0a")
    base = f"/api/v1/organizations/{org.id}/endpoints"
    params = {"device_id": device["device_id"], "app": "x" * 80}
    first = client.get(f"{base}/hostname-suggestion", headers=headers, params=params).json()["hostname"]
    created = client.post(base, headers=headers, json={"device_id": device["device_id"], "hostname": first, "port": 80})
    assert created.status_code == 201, created.text
    second = client.get(f"{base}/hostname-suggestion", headers=headers, params=params).json()
    assert second["hostname"] == app_address(db_session, f"{'x' * 48}-2", device)
    assert second["available"] is True


def test_another_organization_cannot_use_a_devices_address(client: TestClient, db_session: Session) -> None:
    _org, _headers, token, _release = _setup_release(client, db_session)
    device = _register_device(client, token, name="pi", mac="aa:bb:cc:dd:10:02")
    other_owner = create_user(db_session, email="globex-owner@example.com")
    other_org, _ = create_org_with_owner(db_session, other_owner, name="Globex", slug="globex")
    other_headers = auth_header(client, "globex-owner@example.com")
    other_token = client.post(
        f"/api/v1/organizations/{other_org.id}/registration-tokens", headers=other_headers, json={"name": "t"}
    ).json()["token"]
    # The same name and the same end of the MAC address: still its own ID.
    other = _register_device(client, other_token, name="pi", mac="11:22:33:dd:10:02")
    base = f"/api/v1/organizations/{other_org.id}/endpoints"
    stolen = client.post(
        base,
        headers=other_headers,
        json={"device_id": other["device_id"], "hostname": app_address(db_session, "shop", device), "port": 80},
    )
    assert stolen.status_code == 422, stolen.text
    own = client.post(
        base,
        headers=other_headers,
        json={"device_id": other["device_id"], "hostname": app_address(db_session, "shop", other), "port": 80},
    )
    assert own.status_code == 201, own.text


def test_address_from_before_device_public_ids_keeps_working(client: TestClient, db_session: Session) -> None:
    org, headers, token, _release = _setup_release(client, db_session)
    device = _register_device(client, token, name="pi", mac="aa:bb:cc:dd:10:06")
    base = f"/api/v1/organizations/{org.id}/endpoints"
    endpoint = client.post(
        base,
        headers=headers,
        json={"device_id": device["device_id"], "hostname": app_address(db_session, "old", device), "port": 80},
    ).json()
    legacy = f"old-dd1006.{org.slug}.{DOMAIN}"
    row = db_session.get(ApplicationEndpoint, uuid.UUID(endpoint["id"]))
    row.hostname = legacy
    db_session.commit()

    own = client.get(
        f"{base}/hostname-check",
        headers=headers,
        params={"device_id": device["device_id"], "hostname": legacy, "endpoint_id": endpoint["id"]},
    ).json()
    assert own["available"] is True
    same = client.patch(f"{base}/{endpoint['id']}", headers=headers, json={"hostname": legacy, "port": 81})
    assert same.status_code == 200, same.text
    assert same.json()["hostname"] == legacy
    other_old = client.patch(
        f"{base}/{endpoint['id']}", headers=headers, json={"hostname": f"new-dd1006.{org.slug}.{DOMAIN}"}
    )
    assert other_old.status_code == 422
    moved = client.patch(
        f"{base}/{endpoint['id']}", headers=headers, json={"hostname": app_address(db_session, "new", device)}
    )
    assert moved.status_code == 200, moved.text


def test_deploy_without_hostname_uses_suggestion(client: TestClient, db_session: Session) -> None:
    org, headers, token, _ = _setup_release(client, db_session)
    release = _docker_web_release(client, org.id, headers)
    device = _register_device(client, token, name="Pi Deploy", mac="aa:bb:cc:dd:10:04")
    created = client.post(
        f"/api/v1/organizations/{org.id}/deployments",
        headers=headers,
        json={
            "artifact_id": release["id"],
            "target": {"device_ids": [device["device_id"]]},
            "endpoint": {"port": 80},
        },
    )
    assert created.status_code == 201, created.text
    listed = client.get(
        f"/api/v1/organizations/{org.id}/endpoints", headers=headers, params={"device_id": device["device_id"]}
    ).json()
    assert [e["hostname"] for e in listed] == [app_address(db_session, "camera-agent", device)]


def test_own_address_only_counts_on_its_own_device(client: TestClient, db_session: Session) -> None:
    org, headers, token, _release = _setup_release(client, db_session)
    device = _register_device(client, token, name="pi", mac="aa:bb:cc:dd:10:07")
    other = _register_device(client, token, name="pi-2", mac="aa:bb:cc:dd:10:08")
    base = f"/api/v1/organizations/{org.id}/endpoints"
    hostname = app_address(db_session, "own", device)
    endpoint = client.post(
        base, headers=headers, json={"device_id": device["device_id"], "hostname": hostname, "port": 80}
    ).json()

    def check(device_id: str) -> dict:
        return client.get(
            f"{base}/hostname-check",
            headers=headers,
            params={"device_id": device_id, "hostname": hostname, "endpoint_id": endpoint["id"]},
        ).json()

    assert check(device["device_id"])["available"] is True
    assert check(other["device_id"])["available"] is False


def test_redeploy_keeps_an_older_address_however_it_is_spelled(client: TestClient, db_session: Session) -> None:
    org, headers, token, _ = _setup_release(client, db_session)
    release = _docker_web_release(client, org.id, headers)
    device = _register_device(client, token, name="pi", mac="aa:bb:cc:dd:10:09")
    deployments = f"/api/v1/organizations/{org.id}/deployments"
    body = {"artifact_id": release["id"], "target": {"device_ids": [device["device_id"]]}}
    first = client.post(deployments, headers=headers, json={**body, "endpoint": {"port": 80}})
    assert first.status_code == 201, first.text
    row = db_session.scalar(select(ApplicationEndpoint))
    row.hostname = f"old.{DOMAIN}"
    db_session.commit()

    again = client.post(
        deployments, headers=headers, json={**body, "endpoint": {"hostname": f"Old.{DOMAIN}.", "port": 80}}
    )
    assert again.status_code == 201, again.text
    db_session.expire_all()
    assert db_session.scalar(select(ApplicationEndpoint)).hostname == f"old.{DOMAIN}"
