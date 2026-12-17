"""Built-in device types (app/devices/catalog.py): families, badges, org creation and sync."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.cli.main import sync_device_types
from app.devices.catalog import CATALOG, FAMILY_KEYS, infer_family, install_catalog
from app.devices.models import DeviceType, DeviceTypeCatalogOffer
from app.devices.naming import match_device_type
from app.tenancy.repository import OrganizationRepository
from tests.conftest import auth_header, create_org_with_owner, create_user


def _catalog_types() -> list[DeviceType]:
    return [
        DeviceType(
            name=entry.name,
            slug=entry.key,
            manufacturer=entry.manufacturer,
            model=entry.model,
            metadata_=entry.metadata(),
        )
        for entry in CATALOG
    ]


def _types(session: Session, organization_id) -> list[DeviceType]:
    return list(session.scalars(select(DeviceType).where(DeviceType.organization_id == organization_id)))


def test_catalog_entries_are_well_formed() -> None:
    keys = [entry.key for entry in CATALOG]
    assert len(keys) == len(set(keys))
    assert len({entry.name.casefold() for entry in CATALOG}) == len(CATALOG)
    for entry in CATALOG:
        assert entry.family in FAMILY_KEYS, entry.key
        assert 0 < len(entry.badge) <= 6, entry.key
        assert len(entry.name) <= 120 and len(entry.key) <= 100
    # Badges tell models of one family apart.
    for family in FAMILY_KEYS:
        badges = [entry.badge for entry in CATALOG if entry.family == family]
        assert len(badges) == len(set(badges)), family


@pytest.mark.parametrize(
    ("reported", "key"),
    [(report, entry.key) for entry in CATALOG for report in entry.reports],
)
def test_every_reported_model_matches_exactly_its_own_type(reported: str, key: str) -> None:
    matched = match_device_type(reported, _catalog_types())
    assert matched is not None, f"{reported!r} matched nothing (tie or no fit)"
    assert matched.slug == key


@pytest.mark.parametrize(
    ("reported", "key"),
    [
        ("Raspberry Pi 4 Model B Rev 1.1", "raspberry-pi-4"),
        ("Raspberry Pi 3 Model B Rev 1.2", "raspberry-pi-3"),
        ("Raspberry Pi 3 Model A Plus Rev 1.0", "raspberry-pi-3"),
        ("Raspberry Pi Compute Module 4S Rev 1.0", None),
        ("NVIDIA Jetson Orin Nano Engineering Reference Developer Kit Super", "jetson-orin-nano"),
        ("Jetson-AGX", "jetson-agx-xavier"),
        ("Standard PC (Q35 + ICH9, 2009)", None),
        ("To be filled by O.E.M.", None),
        ("", None),
    ],
)
def test_other_reported_models(reported: str, key: str | None) -> None:
    matched = match_device_type(reported, _catalog_types())
    assert (matched.slug if matched else None) == key


@pytest.mark.parametrize(
    ("fields", "family"),
    [
        ({"name": "Raspberry Pi 4 gateway"}, "raspberry-pi"),
        ({"name": "Lab board", "manufacturer": "NVIDIA"}, "jetson"),
        ({"name": "Jetson Orin"}, "jetson"),
        ({"name": "BeagleV"}, "beagleboard"),
        ({"name": "Edge server", "architecture": "x86_64"}, "x86"),
        ({"name": "Gateway", "architecture": "arm64"}, None),
    ],
)
def test_infer_family(fields: dict, family: str | None) -> None:
    args = {"name": None, "manufacturer": None, "model": None, "architecture": None, **fields}
    assert infer_family(**args) == family


def test_new_organization_gets_the_catalog(db_session: Session) -> None:
    owner = create_user(db_session, email="owner@example.com")
    org = OrganizationRepository(db_session).create(
        name="Fresh", slug="fresh", description=None, created_by_user_id=owner.id
    )
    db_session.commit()
    rows = {row.slug: row for row in _types(db_session, org.id)}
    assert set(rows) == {entry.key for entry in CATALOG}
    pi5 = rows["raspberry-pi-5"]
    assert (pi5.family, pi5.badge, pi5.metadata_["builtin"], pi5.metadata_["support"]) == (
        "raspberry-pi",
        "5",
        "raspberry-pi-5",
        "tested",
    )
    assert rows["jetson-nano"].metadata_["support"] == "untested"
    # Secure default: no host access on any built-in type.
    assert all("stack" not in row.capabilities for row in rows.values())


def test_api_created_organization_gets_the_catalog(client: TestClient, db_session: Session) -> None:
    create_user(db_session, email="owner@example.com")
    headers = auth_header(client, "owner@example.com")
    created = client.post("/api/v1/organizations", headers=headers, json={"name": "Via API"})
    assert created.status_code == 201, created.text
    listed = client.get(f"/api/v1/organizations/{created.json()['id']}/device-types", headers=headers)
    assert listed.status_code == 200
    assert len(listed.json()) == len(CATALOG)
    families = {item["family"] for item in listed.json()}
    assert families == {"raspberry-pi", "jetson", "beagleboard", "x86"}


def test_install_skips_clashes_and_fills_their_family(db_session: Session) -> None:
    owner = create_user(db_session, email="owner@example.com")
    org, _ = create_org_with_owner(db_session, owner)
    # Same slug, same name (other case), and a type that fits the board model.
    db_session.add_all(
        [
            DeviceType(organization_id=org.id, name="My Pi 4", slug="raspberry-pi-4"),
            DeviceType(organization_id=org.id, name="beagleplay", slug="bp"),
            DeviceType(organization_id=org.id, name="RPi5", slug="rpi5", manufacturer="Raspberry Pi", model="5"),
            DeviceType(
                organization_id=org.id,
                name="Orin Nano Super",
                slug="jetson-orin-nano-super",
                manufacturer="NVIDIA",
                model="Jetson Orin Nano",
                family="other",
            ),
        ]
    )
    db_session.flush()
    created = install_catalog(db_session, org.id)
    db_session.commit()
    slugs = {row.slug for row in created}
    assert not slugs & {"raspberry-pi-4", "beagleplay", "raspberry-pi-5", "jetson-orin-nano"}
    assert len(created) == len(CATALOG) - 4
    rows = {row.slug: row for row in _types(db_session, org.id)}
    assert (rows["rpi5"].family, rows["rpi5"].badge) == ("raspberry-pi", "5")
    assert rows["jetson-orin-nano-super"].family == "other"  # a family that was set is kept
    # The user's types still get suggested: no tie with a built-in type.
    every = list(rows.values())
    assert match_device_type("Raspberry Pi 5 Model B Rev 1.0", every).slug == "rpi5"
    assert match_device_type("NVIDIA Jetson Orin Nano Developer Kit", every).slug == "jetson-orin-nano-super"


def test_sync_is_idempotent_and_never_brings_back_a_deleted_type(db_session: Session) -> None:
    owner = create_user(db_session, email="owner@example.com")
    org, _ = create_org_with_owner(db_session, owner)
    assert len(install_catalog(db_session, org.id)) == len(CATALOG)
    db_session.commit()
    assert install_catalog(db_session, org.id) == []
    deleted = db_session.scalar(
        select(DeviceType).where(DeviceType.organization_id == org.id, DeviceType.slug == "jetson-nano")
    )
    db_session.delete(deleted)
    db_session.commit()
    assert install_catalog(db_session, org.id) == []
    offers = db_session.scalars(
        select(DeviceTypeCatalogOffer.key).where(DeviceTypeCatalogOffer.organization_id == org.id)
    ).all()
    assert set(offers) == {entry.key for entry in CATALOG}


def test_sync_command_adds_the_catalog_to_existing_organizations(db_session: Session, monkeypatch) -> None:
    owner = create_user(db_session, email="owner@example.com")
    org, _ = create_org_with_owner(db_session, owner)
    # The command opens its own session; give it this test's.
    monkeypatch.setattr("app.cli.main.SessionLocal", lambda: _NoClose(db_session))
    assert sync_device_types() == 0
    assert len(_types(db_session, org.id)) == len(CATALOG)


class _NoClose:
    def __init__(self, session: Session) -> None:
        self._session = session

    def __getattr__(self, name: str):
        return getattr(self._session, name)

    def close(self) -> None:
        pass


def test_family_and_badge_on_create_and_update(client: TestClient, db_session: Session) -> None:
    owner = create_user(db_session, email="owner@example.com")
    org, _ = create_org_with_owner(db_session, owner)
    headers = auth_header(client, "owner@example.com")
    base = f"/api/v1/organizations/{org.id}/device-types"

    inferred = client.post(base, headers=headers, json={"name": "Raspberry Pi 4 gateway"})
    assert inferred.status_code == 201, inferred.text
    assert (inferred.json()["family"], inferred.json()["badge"]) == ("raspberry-pi", None)

    explicit = client.post(base, headers=headers, json={"name": "Rock 5B", "family": "other", "badge": " R5B "})
    assert (explicit.json()["family"], explicit.json()["badge"]) == ("other", "R5B")

    for bad in ({"name": "X", "family": "toaster"}, {"name": "Y", "badge": "TOOLONG"}):
        assert client.post(base, headers=headers, json=bad).status_code == 422

    type_id = explicit.json()["id"]
    changed = client.patch(f"{base}/{type_id}", headers=headers, json={"family": "x86", "badge": "PC"})
    assert (changed.json()["family"], changed.json()["badge"]) == ("x86", "PC")
    cleared = client.patch(f"{base}/{type_id}", headers=headers, json={"family": None, "badge": None})
    assert (cleared.json()["family"], cleared.json()["badge"]) == (None, None)
    untouched = client.patch(f"{base}/{type_id}", headers=headers, json={"description": "SBC"})
    assert untouched.json()["family"] is None


def test_families_route(client: TestClient, db_session: Session) -> None:
    owner = create_user(db_session, email="owner@example.com")
    org, _ = create_org_with_owner(db_session, owner)
    headers = auth_header(client, "owner@example.com")
    response = client.get(f"/api/v1/organizations/{org.id}/device-type-families", headers=headers)
    assert response.status_code == 200
    assert [item["key"] for item in response.json()] == ["raspberry-pi", "jetson", "beagleboard", "x86", "other"]
    assert response.json()[1]["label"] == "NVIDIA Jetson"


def test_a_broad_type_does_not_block_the_specific_built_in_types(db_session: Session) -> None:
    owner = create_user(db_session, email="owner@example.com")
    org, _ = create_org_with_owner(db_session, owner)
    db_session.add(DeviceType(organization_id=org.id, name="Raspberry Pi", slug="pi"))
    db_session.flush()
    created = {row.slug for row in install_catalog(db_session, org.id)}
    db_session.commit()
    assert {"raspberry-pi-4", "raspberry-pi-5", "raspberry-pi-cm4"} <= created
    broad = db_session.scalar(select(DeviceType).where(DeviceType.slug == "pi"))
    assert broad.badge is None
    # The specific type still wins the suggestion.
    assert match_device_type("Raspberry Pi 5 Model B Rev 1.0", _types(db_session, org.id)).slug == "raspberry-pi-5"


def test_replacing_metadata_keeps_the_catalog_keys(client: TestClient, db_session: Session) -> None:
    owner = create_user(db_session, email="owner@example.com")
    org, _ = create_org_with_owner(db_session, owner)
    install_catalog(db_session, org.id)
    db_session.commit()
    headers = auth_header(client, "owner@example.com")
    xavier = db_session.scalar(
        select(DeviceType).where(DeviceType.organization_id == org.id, DeviceType.slug == "jetson-agx-xavier")
    )
    response = client.patch(
        f"/api/v1/organizations/{org.id}/device-types/{xavier.id}",
        headers=headers,
        json={"metadata": {"owner": "lab", "support": "tested"}},
    )
    assert response.status_code == 200, response.text
    metadata = response.json()["metadata"]
    assert metadata == {
        "owner": "lab",
        "support": "tested",
        "builtin": "jetson-agx-xavier",
        "match_models": ["Jetson-AGX"],
    }
