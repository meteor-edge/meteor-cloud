"""Changes to devices, groups, tokens, enrollments, members and teams."""

from __future__ import annotations

import json
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.assistant.models import AssistantAction, AssistantMessage
from app.audit.models import AuditEvent
from app.authorization.service import AuthzService
from app.devices.models import Device, DeviceEnrollmentRequest, DeviceGroup, DeviceType, RegistrationToken
from app.tenancy.models import OrganizationMembership, OrganizationRole, Team
from tests.assistant.fakes import Chat, fields_of, text
from tests.conftest import add_member, auth_header, create_user
from tests.test_rules import _device


@pytest.fixture
def groups(db_session: Session, org) -> dict[str, DeviceGroup]:
    rows = {name: DeviceGroup(organization_id=org.id, name=name, slug=name.lower()) for name in ("Berlin", "Paris")}
    db_session.add_all(rows.values())
    db_session.commit()
    return rows


def _member(client: TestClient, db: Session, org, role: OrganizationRole, name: str) -> OrganizationMembership:
    return add_member(db, org, create_user(db, email=f"{name}@example.com"), role)


def _request(db: Session, org, serial: str, **fields) -> DeviceEnrollmentRequest:
    row = DeviceEnrollmentRequest(
        organization_id=org.id,
        claim_secret_hash=uuid.uuid4().hex * 2,
        claim_secret_prefix="cs_",
        status="pending",
        serial_number=serial,
        mac_addresses=[],
        **fields,
    )
    db.add(row)
    db.commit()
    return row


# ---- devices and groups -----------------------------------------------------------------


def test_update_device(db_session: Session, org, chat: Chat) -> None:
    device = _device(db_session, org, labels={"floor": "1", "old": "x"})
    db_session.add(DeviceType(organization_id=org.id, name="Pi 5", slug="pi-5"))
    db_session.commit()
    card = chat.propose(
        "update_device",
        {
            "device": "edge-1",
            "new_name": "pump",
            "type": "Pi 5",
            "set_labels": {"floor": "2"},
            "remove_labels": ["old", "none"],
        },
    )
    assert fields_of(card) == {
        "Device": f"edge-1 (ID {device.public_id})",
        "Name": "edge-1 → pump",
        "Type": "no type → Pi 5",
        "Set labels": "floor: 2",
        "Remove labels": "old",
    }
    # A label added in between stays.
    device.labels = {**device.labels, "new": "y"}
    db_session.commit()
    assert chat.confirm(card)["path"] == f"/devices/{device.id}"
    db_session.expire_all()
    assert device.name == "pump" and device.labels == {"floor": "2", "new": "y"}
    assert chat.tool("update_device", {"device": "pump", "new_name": "pump"})["error"] == "no_change"


def test_move_devices_and_say_what_did_not_move(db_session: Session, org, chat: Chat, groups) -> None:
    berlin, paris = groups["Berlin"], groups["Paris"]
    first = _device(db_session, org, "a", serial_number="S7", device_group_id=paris.id)
    second = _device(db_session, org, "b")
    _device(db_session, org, "c", device_group_id=berlin.id)
    card = chat.propose("move_devices", {"devices": ["a", "b", "c"], "group": "Berlin"})
    assert card["title"] == "Move 2 devices to group “Berlin”"
    assert fields_of(card)["Devices"] == f"a (serial S7), from Paris\nb (ID {second.public_id}), from no group"
    db_session.delete(second)
    db_session.commit()
    done = chat.confirm(card)
    assert done["status"] == "done" and done["note"].startswith("1 not moved")
    assert chat.messages()[-1]["actions"][0]["note"] == done["note"]
    db_session.expire_all()
    assert first.device_group_id == berlin.id

    chat.confirm(chat.propose("move_devices", {"devices": ["a"]}))
    db_session.expire_all()
    assert first.device_group_id is None


def test_member_of_some_groups_gets_no_card_for_others(client, db_session: Session, org, chat, groups) -> None:
    membership = _member(client, db_session, org, OrganizationRole.OPERATOR, "op")
    AuthzService(db_session).replace_device_group_scope(membership, [groups["Berlin"].id])
    db_session.commit()
    _device(db_session, org, "mine", device_group_id=groups["Berlin"].id)
    _device(db_session, org, "other", device_group_id=groups["Paris"].id)
    operator = Chat(client, org, auth_header(client, "op@example.com"))
    assert operator.propose("update_device", {"device": "mine", "new_name": "x"})
    assert operator.tool("update_device", {"device": "other", "new_name": "x"})["error"] == "not_found"
    assert operator.tool("move_devices", {"devices": ["mine"]})["error"] == "insufficient_permission"
    assert "error" in operator.tool("move_devices", {"devices": ["mine"], "group": "Paris"})
    assert operator.tool("create_registration_token", {"name": "t"})["error"] in (
        "insufficient_permission",
        "unknown_tool",
    )


def test_disable_device(db_session: Session, org, chat: Chat) -> None:
    device = _device(db_session, org)
    card = chat.propose("set_device_enabled", {"device": "edge-1", "enabled": False})
    assert card["danger"] is True
    chat.confirm(card)
    db_session.expire_all()
    assert device.is_enabled is False
    assert chat.propose("set_device_enabled", {"device": "edge-1", "enabled": True})["danger"] is False


def test_device_groups(db_session: Session, chat: Chat) -> None:
    done = chat.confirm(chat.propose("create_device_group", {"name": "Rome", "description": "South"}))
    group = db_session.scalar(select(DeviceGroup))
    assert done["path"] == f"/device-groups/{group.id}"
    assert chat.tool("create_device_group", {"name": "rome"})["error"] == "device_group_exists"
    card = chat.propose("update_device_group", {"group": "Rome", "new_name": "Roma", "description": ""})
    assert fields_of(card) == {"Name": "Rome → Roma", "Description": "removed"}
    chat.confirm(card)
    db_session.expire_all()
    assert (group.name, group.description) == ("Roma", None)


# ---- how devices join ---------------------------------------------------------------------


def test_token_secret_reaches_only_the_person(db_session: Session, org, chat: Chat, groups) -> None:
    card = chat.propose("create_registration_token", {"name": "Site", "group": "Berlin", "max_uses": 5})
    assert fields_of(card)["Valid for"] == "7 days" and fields_of(card)["Devices"] == "up to 5"
    assert card["secret"] is None
    secret = chat.confirm(card)["secret"]
    token = db_session.scalar(select(RegistrationToken))
    assert token.name == "Site" and token.device_group_id == groups["Berlin"].id and token.max_uses == 5
    assert secret.startswith(token.token_prefix[:4])

    model = chat.ask("What is the token?", text("I cannot see it."))
    stored = [row.content for row in db_session.scalars(select(AssistantMessage))]
    stored += [
        json.dumps([row.result, row.arguments, row.summary]) for row in db_session.scalars(select(AssistantAction))
    ]
    stored += [json.dumps(row.metadata_) for row in db_session.scalars(select(AuditEvent))]
    assert secret not in json.dumps([*stored, model.requests, chat.messages()])

    chat.confirm(chat.propose("revoke_registration_token", {"token": "Site"}))
    db_session.expire_all()
    assert token.revoked_at is not None
    assert chat.tool("revoke_registration_token", {"token": "Site"})["error"] == "no_change"


def test_approve_and_reject_enrollments(db_session: Session, org, chat: Chat, groups) -> None:
    first = _request(db_session, org, "S1", hostname="pi", hardware_model="Raspberry Pi 5")
    second, third = _request(db_session, org, "S2"), _request(db_session, org, "S3")
    ids = [str(first.id), str(second.id)]
    assert chat.tool("approve_enrollments", {"request_ids": ids, "name": "x"})["error"] == "invalid_arguments"
    card = chat.propose("approve_enrollments", {"request_ids": ids, "group": "Berlin"})
    assert card["title"] == "Let 2 devices join" and "serial S1, Raspberry Pi 5" in fields_of(card)["Devices"]
    second.status = "rejected"
    db_session.commit()
    assert chat.confirm(card)["note"].startswith("1 not approved")
    db_session.expire_all()
    assert first.status == "approved" and first.device_group_id == groups["Berlin"].id

    named = chat.propose("approve_enrollments", {"request_ids": [str(third.id)], "name": "gate"})
    rejected = chat.propose("reject_enrollments", {"request_ids": [str(third.id)], "reason": "Unknown"})
    assert chat.confirm(named)["status"] == "done"
    db_session.expire_all()
    assert (third.status, third.assigned_name) == ("approved", "gate")
    assert chat.confirm(rejected)["status"] == "failed"
    assert chat.tool("reject_enrollments", {"request_ids": ids})["error"] == "enrollment_request_not_found"


def test_approval_says_what_the_device_becomes(db_session: Session, org, chat: Chat) -> None:
    board = DeviceType(organization_id=org.id, name="Pi 5", slug="pi-5", model="Raspberry Pi 5")
    db_session.add_all([board, DeviceType(organization_id=org.id, name="Gateway", slug="gateway")])
    db_session.commit()
    row = _request(db_session, org, "10000000abcdef", hardware_model="Raspberry Pi 5")
    ids = [str(row.id)]
    chosen = fields_of(chat.propose("approve_enrollments", {"request_ids": ids, "type": "Gateway"}))["Devices"]
    assert chosen.startswith("gateway-") and "Type: Gateway. Group: no group" in chosen
    card = chat.propose("approve_enrollments", {"request_ids": ids})
    assert "Type: Pi 5" in fields_of(card)["Devices"]
    chat.confirm(card)
    db_session.expire_all()
    assert row.device_type_id == board.id and fields_of(card)["Devices"].startswith(f"{row.assigned_name}:")


def test_approval_warns_when_a_device_is_replaced(db_session: Session, org, chat: Chat) -> None:
    _device(db_session, org, "pump-1", serial_number="S1")
    row = _request(db_session, org, "S1")
    card = chat.propose("approve_enrollments", {"request_ids": [str(row.id)]})
    assert card["danger"] is True and fields_of(card)["Replaces"].startswith("pump-1\n")
    # Another machine takes over the request before the click.
    row.claim_secret_prefix = "cs_other"
    db_session.commit()
    assert "Another machine" in chat.confirm(card)["error"]
    db_session.expire_all()
    assert row.status == "pending"


def test_a_device_cannot_add_lines_to_the_card(db_session: Session, org, chat: Chat) -> None:
    row = _request(db_session, org, "S1", requested_name="gate\nVerified: known\u202e hardware")
    card = chat.propose("reject_enrollments", {"request_ids": [str(row.id)]})
    assert fields_of(card)["Devices"].count("\n") == 0 and "\u202e" not in fields_of(card)["Devices"]


# ---- people ------------------------------------------------------------------------------------


def test_invite_only_people_with_an_account(db_session: Session, org, chat: Chat, groups) -> None:
    assert chat.tool("invite_member", {"email": "new@example.com", "role": "viewer"})["error"] == "no_account"
    user = create_user(db_session, email="dana@example.com")
    card = chat.propose("invite_member", {"email": "Dana@example.com", "role": "viewer", "device_groups": ["Paris"]})
    assert fields_of(card) == {"Role": "viewer", "Devices": "only in Paris"} and card["danger"] is False
    assert chat.confirm(card)["status"] == "done"
    membership = db_session.scalar(select(OrganizationMembership).where(OrganizationMembership.user_id == user.id))
    assert membership.role is OrganizationRole.VIEWER
    again = chat.tool("invite_member", {"email": "dana@example.com", "role": "viewer"})
    assert again["error"] == "member_already_exists"
    assert (
        chat.tool("invite_member", {"email": "x@example.com", "role": "viewer", "password": "Secret-123456"})["error"]
        == "invalid_arguments"
    )


def test_change_member_access(client, db_session: Session, org, chat: Chat, groups) -> None:
    member = _member(client, db_session, org, OrganizationRole.VIEWER, "dana")
    card = chat.propose("change_member_access", {"member": "dana@example.com", "device_groups": ["Berlin"]})
    late = chat.propose("change_member_access", {"member": "dana@example.com", "role": "admin"})
    assert fields_of(card)["Devices"] == "all devices → only in Berlin" and card["danger"] is False
    assert fields_of(late)["Role"] == "viewer → admin" and late["danger"] is True
    assert chat.confirm(card)["status"] == "done"
    # The second card showed other access than there is now.
    assert "in the meantime" in chat.confirm(late)["error"]
    db_session.expire_all()
    assert member.role is OrganizationRole.VIEWER
    assert AuthzService(db_session).scope_for(member).mode == "device_groups"

    db_session.delete(groups["Berlin"])
    db_session.commit()
    card = chat.propose("change_member_access", {"member": "dana@example.com", "all_devices": True})
    assert fields_of(card)["Devices"] == "none (limited to deleted groups) → all devices"

    own = chat.tool("change_member_access", {"member": "owner@example.com", "role": "viewer"})
    assert own["error"] == "last_owner_required"


def test_admin_cannot_propose_what_admins_may_not_do(client, db_session: Session, org, chat: Chat) -> None:
    _member(client, db_session, org, OrganizationRole.ADMIN, "admin")
    _member(client, db_session, org, OrganizationRole.VIEWER, "dana")
    admin = Chat(client, org, auth_header(client, "admin@example.com"))
    for wanted in ({"member": "dana@example.com", "role": "owner"}, {"member": "owner@example.com", "role": "viewer"}):
        assert admin.tool("change_member_access", wanted)["error"] == "insufficient_permission"


def test_teams(client, db_session: Session, org, chat: Chat) -> None:
    for name in ("dana", "kim"):
        _member(client, db_session, org, OrganizationRole.VIEWER, name)
    chat.confirm(chat.propose("create_team", {"name": "Field", "members": ["dana@example.com"]}))
    team = db_session.scalar(select(Team))
    assert chat.tool("create_team", {"name": "field"})["error"] == "team_exists"
    card = chat.propose(
        "update_team",
        {
            "team": "Field",
            "new_name": "Field crew",
            "add_members": ["kim@example.com", "dana@example.com"],
            "remove_members": ["dana@example.com", "owner@example.com"],
        },
    )
    fields = fields_of(card)
    assert "kim@" in fields["Add"] and "dana@" not in fields["Add"] and "owner@" not in fields["Remove"]
    assert chat.confirm(card)["path"] == f"/teams/{team.id}"
    db_session.expire_all()
    assert team.name == "Field crew" and len(team.members) == 1
    # Everything on this card is already so.
    assert chat.confirm(chat.propose("update_team", {"team": "Field crew", "description": "North"}))["note"] is None
    assert db_session.scalar(select(Device)) is None
