"""MeteorHub web addresses: an app with ``web`` gets an endpoint with its Deploy, kept by updates."""

# ruff: noqa: F811  (pytest fixtures imported from test_hub_api)
from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

import app.hub.catalog as hub_catalog
from app.artifacts.models import Artifact
from app.authorization.service import AuthzService
from app.deployments.models import Deployment
from app.deployments.service import DeploymentService
from app.devices.models import DeviceGroup, DeviceType
from app.endpoints.models import ApplicationEndpoint
from app.hub.catalog import CatalogError, load
from app.tenancy.models import OrganizationRole
from tests.conftest import add_member, auth_header, create_user
from tests.test_hub_api import SAMPLE, _device, _install, _url, devices_finish, org, platform_tag  # noqa: F401

GATEWAY = "thingsboard-gateway"
WEB = 'web = { service = "gateway", port = 8088, label = "Open the gateway", login = "app" }\n'


@pytest.fixture
def web_catalog(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """The shipped catalog, with a web page on the gateway (published on device port 8088)."""
    folder = tmp_path / "catalog"
    shutil.copytree(hub_catalog.CATALOG_DIR, folder)
    manifest = folder / GATEWAY / "app.toml"
    text = manifest.read_text().replace("\nupstream = ", f"\n{WEB}upstream = ", 1)
    text = text.replace("platform_image = true\n", 'platform_image = true\nports = ["8088:8088"]\n', 1)
    manifest.write_text(text)
    monkeypatch.setattr(hub_catalog, "CATALOG_DIR", folder)
    hub_catalog.catalog.cache_clear()
    yield manifest
    hub_catalog.catalog.cache_clear()


def _endpoints(db_session: Session) -> list[ApplicationEndpoint]:
    db_session.expire_all()
    return list(db_session.scalars(select(ApplicationEndpoint)))


def test_install_gives_the_app_a_web_address(client: TestClient, db_session: Session, org, web_catalog) -> None:
    organization, headers = org
    device = _device(db_session, organization)
    assert _install(client, organization, headers, device).status_code == 201, "install"
    (endpoint,) = _endpoints(db_session)
    assert endpoint.workload_key == f"hub-{GATEWAY}" and endpoint.port == 8088
    assert endpoint.hostname.startswith("thingsboard-gateway-") and device.public_id in endpoint.hostname
    installed = client.get(_url(organization, "/installed"), headers=headers).json()
    gateway = next(item for item in installed if item["app"] == GATEWAY)
    assert gateway["url"] == f"https://{endpoint.hostname}"
    detail = client.get(_url(organization, f"/devices/{device.id}/apps/{GATEWAY}"), headers=headers).json()
    assert detail["url"] == gateway["url"]
    # The broker and the bridge have no web page.
    assert all(item["url"] is None for item in installed if item["app"] != GATEWAY)

    # Updates keep the address.
    web_catalog.write_text(web_catalog.read_text().replace('version = "', 'version = "9', 1))
    hub_catalog.catalog.cache_clear()
    updated = client.post(_url(organization, f"/devices/{device.id}/apps/{GATEWAY}/update"), headers=headers)
    assert updated.status_code == 201, updated.text
    assert [(row.hostname, row.enabled) for row in _endpoints(db_session)] == [(endpoint.hostname, True)]


def test_web_address_off_or_named(client: TestClient, db_session: Session, org, web_catalog) -> None:
    organization, headers = org
    device = _device(db_session, organization)
    off = client.post(
        _url(organization, f"/apps/{GATEWAY}/install"),
        headers=headers,
        json={"device_id": str(device.id), "values": SAMPLE, "web": False},
    )
    assert off.status_code == 201, off.text
    assert _endpoints(db_session) == []
    # An update adds no address the user did not ask for.
    web_catalog.write_text(web_catalog.read_text().replace('version = "', 'version = "9', 1))
    hub_catalog.catalog.cache_clear()
    assert (
        client.post(_url(organization, f"/devices/{device.id}/apps/{GATEWAY}/update"), headers=headers).status_code
        == 201
    )
    assert _endpoints(db_session) == []

    named = client.post(
        _url(organization, f"/apps/{GATEWAY}/install"),
        headers=headers,
        json={
            "device_id": str(device.id),
            "values": SAMPLE,
            "web_hostname": f"plant-{device.public_id}.meteor-edge.com",
        },
    )
    assert named.status_code == 201, named.text
    assert [row.hostname for row in _endpoints(db_session)] == [f"plant-{device.public_id}.meteor-edge.com"]


def test_web_address_by_name_on_several_devices(
    client: TestClient, db_session: Session, org, web_catalog
) -> None:
    """Only the name is given: each device gets <name>-<its public ID>, and a reinstall keeps it."""
    organization, headers = org
    first, second = _device(db_session, organization), _device(db_session, organization)
    # On the second device "plant" is already a manual address of something else (port 9000).
    db_session.add(
        ApplicationEndpoint(
            organization_id=organization.id,
            device_id=second.id,
            hostname=f"plant-{second.public_id}.meteor-edge.com",
            port=9000,
        )
    )
    db_session.commit()

    def install(device, **extra):
        body = {"device_id": str(device.id), "values": SAMPLE, **extra}
        return client.post(_url(organization, f"/apps/{GATEWAY}/install"), headers=headers, json=body)

    for device in (first, second):
        assert install(device, web_name="Plant").status_code == 201
    expected = {f"plant-{first.public_id}.meteor-edge.com", f"plant-2-{second.public_id}.meteor-edge.com"}
    assert expected <= {row.hostname for row in _endpoints(db_session)}
    # Installing again with the same name keeps each address (no "-2", no "-3").
    for device in (first, second):
        assert install(device, web_name="plant").status_code == 201
    assert expected <= {row.hostname for row in _endpoints(db_session)}
    assert len(_endpoints(db_session)) == 3
    # The manual address goes away: the app keeps plant-2 all the same, links to it keep working.
    manual = next(row for row in _endpoints(db_session) if row.port == 9000)
    db_session.delete(manual)
    db_session.commit()
    assert install(second, web_name="plant").status_code == 201
    assert f"plant-2-{second.public_id}.meteor-edge.com" in {row.hostname for row in _endpoints(db_session)}
    assert len(_endpoints(db_session)) == 2

    both = install(first, web_name="plant", web_hostname=f"plant-{first.public_id}.meteor-edge.com")
    assert (both.status_code, both.json()["error"]["code"]) == (422, "invalid_hostname")
    assert install(first, web_name="no spaces").status_code == 422
    assert install(first, web_name="xn--plant").status_code == 422
    # The name stays as typed, and the answer says the whole address.
    renamed = install(first, web_name="plant--room")
    assert renamed.json()["url"] == f"https://plant--room-{first.public_id}.meteor-edge.com"


def test_web_address_needs_a_web_page(client: TestClient, db_session: Session, org) -> None:
    organization, headers = org
    device = _device(db_session, organization)
    refused = client.post(
        _url(organization, f"/apps/{GATEWAY}/install"),
        headers=headers,
        json={"device_id": str(device.id), "values": SAMPLE, "web": True},
    )
    assert (refused.status_code, refused.json()["error"]["code"]) == (422, "hub_app_has_no_web")
    assert _endpoints(db_session) == []


def test_catalog_refuses_a_web_port_nothing_publishes(tmp_path: Path) -> None:
    folder = tmp_path / "catalog"
    shutil.copytree(hub_catalog.CATALOG_DIR, folder)
    manifest = folder / GATEWAY / "app.toml"
    manifest.write_text(manifest.read_text().replace("\nupstream = ", f"\n{WEB}upstream = ", 1))
    with pytest.raises(CatalogError, match="web.port 8088 is not a device port that gateway publishes"):
        load(folder)


def test_each_device_type_gets_its_build(
    client: TestClient, db_session: Session, org, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Variants: a Jetson gets the Jetson build of the broker, another device the default one."""
    folder = tmp_path / "catalog"
    shutil.copytree(hub_catalog.CATALOG_DIR, folder)
    manifest = folder / "mosquitto" / "app.toml"
    jetson = "sha256:" + "1" * 64
    manifest.write_text(
        manifest.read_text() + f'\n[[variants]]\nkey = "jetson"\nmatch = {{ families = ["jetson"] }}\n'
        f'image = {{ service = "mosquitto", tag = "2.1.4-jetson", digest = "{jetson}" }}\n'
        '\n[[variants]]\nkey = "standard"\n'
    )
    monkeypatch.setattr(hub_catalog, "CATALOG_DIR", folder)
    hub_catalog.catalog.cache_clear()
    organization, headers = org
    kind = DeviceType(organization_id=organization.id, name="Orin", slug="orin", family="jetson")
    db_session.add(kind)
    db_session.commit()
    orin = _device(db_session, organization, "orin-1")
    orin.device_type_id = kind.id
    pi = _device(db_session, organization, "pi-1")
    db_session.commit()

    preview = client.post(
        _url(organization, f"/apps/{GATEWAY}/preview"), headers=headers, json={"device_ids": [str(orin.id)]}
    )
    assert preview.status_code == 200, preview.text
    assert _install(client, organization, headers, orin).status_code == 201
    assert _install(client, organization, headers, pi).status_code == 201
    installed = client.get(_url(organization, "/installed"), headers=headers).json()
    brokers = {item["device_name"]: item["variant"] for item in installed if item["app"] == "mosquitto"}
    assert brokers == {"orin-1": "jetson", "pi-1": "standard"}
    services = {
        artifact.metadata_.get("hub_variant"): artifact.spec["services"][0]
        for artifact in db_session.scalars(select(Artifact).where(Artifact.hub_app == "mosquitto"))
    }
    assert (services["jetson"]["image"], services["jetson"].get("image_digest")) == (
        "eclipse-mosquitto:2.1.4-jetson",
        jetson,
    )
    assert services["standard"]["image"] == "eclipse-mosquitto:2.1.4-alpine"
    hub_catalog.catalog.cache_clear()


def test_a_turned_off_address_stays_off_and_keeps_its_protocol(
    client: TestClient, db_session: Session, org, web_catalog
) -> None:
    organization, headers = org
    device = _device(db_session, organization)
    assert _install(client, organization, headers, device).status_code == 201
    (endpoint,) = _endpoints(db_session)
    endpoint.protocol = "https"
    db_session.commit()
    web_catalog.write_text(web_catalog.read_text().replace('version = "', 'version = "9', 1))
    hub_catalog.catalog.cache_clear()
    update = _url(organization, f"/devices/{device.id}/apps/{GATEWAY}/update")
    assert client.post(update, headers=headers).status_code == 201
    (kept,) = _endpoints(db_session)
    assert (kept.protocol, kept.enabled) == ("https", True)

    kept.enabled = False
    db_session.commit()
    web_catalog.write_text(web_catalog.read_text().replace('version = "', 'version = "8', 1))
    hub_catalog.catalog.cache_clear()
    assert client.post(update, headers=headers).status_code == 201
    assert _install(client, organization, headers, device).status_code == 201
    assert [row.enabled for row in _endpoints(db_session)] == [False]


def test_a_taken_address_is_refused_before_anything_is_ordered(
    client: TestClient, db_session: Session, org, web_catalog
) -> None:
    organization, headers = org
    first = _device(db_session, organization, "pi-1")
    second = _device(db_session, organization, "pi-2")
    assert _install(client, organization, headers, first).status_code == 201
    (endpoint,) = _endpoints(db_session)
    deploys = len(db_session.scalars(select(Deployment)).all())
    for name, code in ((endpoint.hostname, "invalid_hostname"), ("plant.other.example", "invalid_hostname")):
        refused = client.post(
            _url(organization, f"/apps/{GATEWAY}/install"),
            headers=headers,
            json={"device_id": str(second.id), "values": SAMPLE, "web_hostname": name},
        )
        assert (refused.status_code, refused.json()["error"]["code"]) == (422, code), refused.text
    taken = f"{endpoint.hostname.split('-', 1)[0]}-x-{second.public_id}.meteor-edge.com"
    endpoint.hostname = taken
    db_session.commit()
    clash = client.post(
        _url(organization, f"/apps/{GATEWAY}/install"),
        headers=headers,
        json={"device_id": str(second.id), "values": SAMPLE, "web_hostname": taken},
    )
    assert (clash.status_code, clash.json()["error"]["code"]) == (409, "hostname_taken"), clash.text
    db_session.expire_all()
    assert len(db_session.scalars(select(Deployment)).all()) == deploys


def test_a_member_of_one_group_publishes_on_its_devices(
    client: TestClient, db_session: Session, org, web_catalog
) -> None:
    organization, _ = org
    device = _device(db_session, organization)
    group = DeviceGroup(organization_id=organization.id, name="Berlin", slug="berlin", labels={}, metadata_={})
    db_session.add(group)
    db_session.flush()
    device.device_group_id = group.id
    member = create_user(db_session, email="ops@example.com")
    membership = add_member(db_session, organization, member, OrganizationRole.OPERATOR)
    AuthzService(db_session).replace_device_group_scope(membership, [group.id])
    db_session.commit()
    headers = auth_header(client, "ops@example.com")
    for _ in range(2):  # A new address, then the same one attached again.
        response = client.post(
            _url(organization, f"/apps/{GATEWAY}/install"),
            headers=headers,
            json={"device_id": str(device.id), "values": SAMPLE, "web": True},
        )
        assert response.status_code == 201, response.text
        assert [row.enabled for row in _endpoints(db_session)] == [True]


@pytest.mark.parametrize("deleted", [False, True])
def test_an_address_turned_off_or_deleted_during_an_update_stays_so(
    client: TestClient, db_session: Session, org, web_catalog, monkeypatch: pytest.MonkeyPatch, deleted: bool
) -> None:
    organization, headers = org
    device = _device(db_session, organization)
    assert _install(client, organization, headers, device).status_code == 201
    web_catalog.write_text(web_catalog.read_text().replace('version = "', 'version = "9', 1))
    hub_catalog.catalog.cache_clear()
    # The bridge changed too, so its Deploy commits before the app's.
    monkeypatch.setattr("app.hub.service.HubService._runs", lambda *args: False)
    real = DeploymentService.create_deployment

    def turned_off(self, **kwargs):
        result = real(self, **kwargs)
        if "MeteorCloud Bridge" in kwargs["payload"].name:
            with Session(db_session.get_bind()) as other:
                row = other.scalar(select(ApplicationEndpoint))
                row.enabled = False
                if deleted:
                    other.delete(row)
                other.commit()
        return result

    monkeypatch.setattr(DeploymentService, "create_deployment", turned_off)
    update = _url(organization, f"/devices/{device.id}/apps/{GATEWAY}/update")
    assert client.post(update, headers=headers).status_code == 201
    assert [row.enabled for row in _endpoints(db_session)] == ([] if deleted else [False])
    preview = client.post(
        _url(organization, f"/apps/{GATEWAY}/preview"), headers=headers, json={"device_ids": [str(device.id)]}
    )
    assert preview.json()["devices"][0]["web_address_off"] is True
    monkeypatch.setattr(DeploymentService, "create_deployment", real)
    # Installing again asks for no address either.
    assert _install(client, organization, headers, device).status_code == 201
    assert [row.enabled for row in _endpoints(db_session)] == ([] if deleted else [False])


def test_an_older_address_can_be_sent_back_unchanged(
    client: TestClient, db_session: Session, org, web_catalog
) -> None:
    organization, headers = org
    device = _device(db_session, organization)
    assert _install(client, organization, headers, device).status_code == 201
    (endpoint,) = _endpoints(db_session)
    endpoint.hostname = "plant.meteor-edge.com"  # From before addresses ended in the device's ID.
    db_session.commit()
    again = client.post(
        _url(organization, f"/apps/{GATEWAY}/install"),
        headers=headers,
        json={"device_id": str(device.id), "values": SAMPLE, "web_hostname": "plant.meteor-edge.com"},
    )
    assert again.status_code == 201, again.text
    assert [row.hostname for row in _endpoints(db_session)] == ["plant.meteor-edge.com"]
