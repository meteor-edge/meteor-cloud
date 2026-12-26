"""Proposed changes: they run once, only when confirmed, as the person who asked."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from app.assistant.models import AssistantAction, AssistantConversation
from app.audit.models import AuditEvent
from app.devices.models import DeviceGroup
from app.identity.models import User
from app.rules.models import Alert, AlertSilence, NotificationIntegration, Rule
from app.rules.service import RuleService
from app.tenancy.models import OrganizationMembership, OrganizationRole
from tests.assistant.fakes import Chat, call, fields_of, text
from tests.conftest import add_member, auth_header, create_user
from tests.test_rules import _definition, _device, _rule, _send, _transition
from tests.test_rules_monitoring import _report

HOT = {"name": "Hot CPU", "conditions": [{"field": "cpu_percent", "operator": "gt", "value": 85}]}


@pytest.fixture
def device(db_session: Session, org):
    device = _device(db_session, org)
    _report(db_session, device, cpu_percent=50, memory_percent=20)
    return device


def _channel(client, org, owner, name="Ops", kind="webhook") -> dict:
    response = client.post(
        f"/api/v1/organizations/{org.id}/notification-integrations",
        headers=owner,
        json={"name": name, "kind": kind, "url": "https://hooks.example.com/x"},
    )
    assert response.status_code == 201, response.text
    return response.json()


def _actions(db: Session, action: str) -> list[AuditEvent]:
    return list(db.scalars(select(AuditEvent).where(AuditEvent.action == action)))


# ---- the confirm flow -------------------------------------------------------------------


def test_nothing_runs_before_confirm_and_then_once(db_session: Session, org, chat: Chat, device) -> None:
    card = chat.propose("create_rule", HOT)
    assert card["status"] == "pending" and card["title"] == "Create rule “Hot CPU”" and card["danger"] is False
    assert db_session.scalar(select(Rule)) is None

    done = chat.confirm(card)
    rule = db_session.scalar(select(Rule))
    assert done["status"] == "done" and done["path"] == f"/rules/{rule.id}"
    assert chat.messages()[-1]["actions"][0]["status"] == "done"

    again = chat.decide(card)
    assert again.status_code == 409 and again.json()["error"]["code"] == "action_decided"
    assert chat.decide(card, "cancel").status_code == 409
    assert len(list(db_session.scalars(select(Rule)))) == 1


def test_confirmed_change_is_audited_as_the_user(client, db_session: Session, org, owner, chat: Chat, device) -> None:
    card = chat.propose("create_rule", HOT)
    chat.confirm(card)
    (own,) = _actions(db_session, "assistant.action.confirm")
    (change,) = _actions(db_session, "rule.create")
    assert own.outcome == "success" and own.metadata_["tool"] == "create_rule"
    for row in (own, change):
        assert row.metadata_["via"] == "assistant" and row.metadata_["assistant_action_id"] == card["id"]
        assert row.actor_user_id == db_session.scalar(select(User.id))
    # Only that request: a change made in the console is not marked.
    _rule(client, org, owner)
    assert sorted("via" in row.metadata_ for row in _actions(db_session, "rule.create")) == [False, True]


def test_model_learns_the_outcome(chat: Chat, device) -> None:
    chat.confirm(chat.propose("create_rule", HOT))
    model = chat.ask("Did it work?", text("Yes."))
    messages = model.requests[0]["messages"]
    outcome = json.loads(messages[-2]["content"])
    assert messages[-2]["role"] == "tool" and outcome["status"] == "done" and outcome["result"]["name"] == "Hot CPU"
    # Providers refuse a result without its call.
    assert messages[-3]["tool_calls"][0]["id"] == messages[-2]["tool_call_id"]

    # Still known a question later, when what tools returned is dropped.
    model = chat.ask("And now?", text("Still."))
    kept = [message for message in model.requests[0]["messages"] if message["role"] == "tool"]
    assert [json.loads(message["content"])["status"] for message in kept] == ["done"]
    # The person does not see it as a message or a tool.
    assert [message["role"] for message in chat.messages()] == ["user", "assistant"] * 3
    assert chat.messages()[1]["tools"] == [] and chat.messages()[3]["actions"] == []


def test_model_cannot_write_its_own_outcome(chat: Chat) -> None:
    chat.ask("Hi", call("action_result", {"status": "done"}), text("Done!"))
    chat.ask("Second", text("Ok"))
    model = chat.ask("Third", text("Ok"))
    assert all(message["role"] in ("system", "user", "assistant") for message in model.requests[0]["messages"])


def test_cancel(db_session: Session, chat: Chat, device) -> None:
    card = chat.propose("create_rule", HOT)
    cancelled = chat.decide(card, "cancel")
    assert cancelled.status_code == 200 and cancelled.json()["status"] == "cancelled"
    assert chat.decide(card).json()["error"]["code"] == "action_decided"
    assert db_session.scalar(select(Rule)) is None
    model = chat.ask("Next", text("Ok"))
    assert "cancelled_by_user" in model.requests[0]["messages"][-2]["content"]


def test_expired(db_session: Session, chat: Chat, device) -> None:
    card = chat.propose("create_rule", HOT)
    db_session.execute(update(AssistantAction).values(expires_at=datetime.now(UTC) - timedelta(seconds=1)))
    db_session.commit()
    assert chat.messages()[-1]["actions"][0]["status"] == "expired"
    refused = chat.decide(card)
    assert refused.status_code == 409 and refused.json()["error"]["code"] == "action_expired"
    assert db_session.scalar(select(Rule)) is None


def test_only_its_own_user_can_decide(client, db_session: Session, org, chat: Chat, device) -> None:
    card = chat.propose("create_rule", HOT)
    add_member(db_session, org, create_user(db_session, email="admin@example.com"), OrganizationRole.ADMIN)
    other = Chat(client, org, auth_header(client, "admin@example.com"))
    assert other.decide(card).status_code == 404 and other.decide(card, "cancel").status_code == 404
    assert other.decide({"id": uuid.uuid4()}).status_code == 404
    assert chat.confirm(card)["status"] == "done"


def test_role_is_checked_again(client, db_session: Session, org, chat: Chat, device) -> None:
    add_member(db_session, org, create_user(db_session, email="admin@example.com"), OrganizationRole.ADMIN)
    admin = Chat(client, org, auth_header(client, "admin@example.com"))
    card = admin.propose("create_rule", HOT)
    viewer = add_member(db_session, org, create_user(db_session, email="v@example.com"), OrganizationRole.VIEWER)
    db_session.execute(
        update(OrganizationMembership)
        .where(OrganizationMembership.user_id == db_session.scalar(select(User.id).where(User.email.like("admin%"))))
        .values(role_id=viewer.role_id)
    )
    db_session.commit()
    assert admin.decide(card).status_code == 403
    assert db_session.scalar(select(Rule)) is None
    # The card stays as it was, and a viewer gets no such tool.
    assert admin.messages()[-1]["actions"][0]["status"] == "pending"
    assert admin.tool("create_rule", HOT)["error"] == "unknown_tool"


def test_refused_change_is_a_failed_card(client, db_session: Session, org, owner, chat: Chat, device) -> None:
    rule = _rule(client, org, owner)
    card = chat.propose("update_rule", {"rule": "High CPU", "severity": "info"})
    changed = client.put(
        f"/api/v1/organizations/{org.id}/rules/{rule['id']}",
        headers=owner,
        json={"definition": _definition(severity="warning")},
    )
    assert changed.status_code == 200, changed.text
    failed = chat.confirm(card)
    assert failed["status"] == "failed" and "changed in the meantime" in failed["error"]
    assert _actions(db_session, "assistant.action.confirm")[0].outcome == "failure"
    assert db_session.scalar(select(Rule)).current_version == 2


def test_crash_is_a_failed_card(db_session: Session, chat: Chat, device, monkeypatch) -> None:
    card = chat.propose("create_rule", HOT)

    def crash(*_args, **_kwargs):
        raise RuntimeError("secret detail")

    monkeypatch.setattr(RuleService, "create_rule", crash)
    failed = chat.confirm(card)
    assert failed["status"] == "failed" and "secret" not in failed["error"]


def test_chat_deleted_while_the_change_runs(db_session: Session, chat: Chat, device, monkeypatch) -> None:
    card = chat.propose("create_rule", HOT)
    create = RuleService.create_rule

    def create_and_delete_chat(self, **kwargs):
        rule = create(self, **kwargs)
        self.session.execute(delete(AssistantConversation))
        self.session.commit()
        return rule

    monkeypatch.setattr(RuleService, "create_rule", create_and_delete_chat)
    assert chat.confirm(card)["status"] == "done"
    assert _actions(db_session, "assistant.action.confirm")[0].outcome == "success"


def test_unstorable_text_does_not_break_the_answer(chat: Chat, device) -> None:
    card = chat.propose("create_rule", {**HOT, "name": "Hot\x00 \ud800CPU"})
    assert card["title"] == "Create rule “Hot ?CPU”"


# ---- rules ------------------------------------------------------------------------------


def test_create_rule_card_and_definition(client, db_session: Session, org, owner, chat: Chat, device) -> None:
    _channel(client, org, owner)
    slack = _channel(client, org, owner, "Chat room", "slack")
    group = DeviceGroup(organization_id=org.id, name="Berlin", slug="berlin")
    db_session.add(group)
    db_session.commit()
    card = chat.propose(
        "create_rule",
        {
            "name": "Busy",
            "conditions": [
                {"field": "cpu_percent", "operator": "gt", "value": 85},
                {"field": "memory_percent", "operator": "between", "value": 80, "max": 95.5},
            ],
            "match": "any",
            "for_minutes": 90,
            "severity": "critical",
            "group": "Berlin",
            "channels": ["ops", "Chat room", slack["id"]],
        },
    )
    fields = fields_of(card)
    assert "above 85" in fields["Alert when"] and " or " in fields["Alert when"]
    assert fields["Alert when"].endswith("between 80 and 95.5, for 90 minutes")
    assert fields["Devices"] == "group Berlin (0 now)" and fields["Severity"] == "critical"
    assert fields["Notify"] == "Ops (webhook), Chat room (slack)"
    chat.confirm(card)
    rule = db_session.scalar(select(Rule))
    saved = RuleService(db_session).definition_of(rule)
    assert saved["condition"]["duration"] == "90m" and saved["scope"] == {"type": "group", "group_id": str(group.id)}
    assert [action["type"] for action in saved["actions"]] == ["alert", "webhook", "notification"]


def test_offline_rule_for_named_devices(db_session: Session, chat: Chat, device) -> None:
    card = chat.propose("create_rule", {"name": "Offline", "no_data_minutes": 10, "devices": ["edge-1"]})
    assert fields_of(card)["Alert when"] == "no data for 10 minutes"
    assert fields_of(card)["Devices"] == "edge-1 (1 now)"
    assert fields_of(card)["Notify"].startswith("nobody")
    assert chat.confirm(card)["status"] == "done"


@pytest.mark.parametrize(
    ("arguments", "code"),
    [
        ({"name": "x"}, "invalid_rule"),
        ({**HOT, "no_data_minutes": 5}, "invalid_rule"),
        ({**HOT, "group": "a", "type": "b"}, "invalid_rule"),
        ({**HOT, "group": "Nowhere"}, "not_found"),
        ({**HOT, "channels": ["Nobody"]}, "not_found"),
        ({"name": "x", "conditions": [{"field": "cpu_temprature", "value": 5}]}, "unknown_metric"),
    ],
)
def test_impossible_rules_are_not_proposed(chat: Chat, device, arguments, code) -> None:
    assert chat.tool("create_rule", arguments)["error"] == code
    assert chat.messages()[-1]["actions"] == []


def test_update_rule_changes_only_what_was_asked(client, db_session: Session, org, owner, chat: Chat, device) -> None:
    channel = _channel(client, org, owner)
    other = _channel(client, org, owner, "Night")
    first = {"type": "webhook", "integration_id": channel["id"], "on": ["firing"]}
    created = _rule(client, org, owner, _definition(actions=[{"type": "alert"}, first]))
    client.post(f"/api/v1/organizations/{org.id}/rules/{created['id']}/disable", headers=owner)

    card = chat.propose(
        "update_rule",
        {
            "rule": "high cpu",
            "conditions": [{"field": "cpu_percent", "operator": "gt", "value": 70}],
            "channels": ["Ops", "Night"],
        },
    )
    fields = fields_of(card)
    assert "above 90, for 5 minutes → " in fields["Alert when"] and fields["Alert when"].endswith(
        "above 70, for 5 minutes"
    )
    assert fields["Notify"] == "Ops (webhook) → Ops (webhook), Night (webhook)"
    assert "Severity" not in fields
    assert chat.confirm(card)["status"] == "done"
    db_session.expire_all()
    rule = db_session.scalar(select(Rule))
    saved = RuleService(db_session).definition_of(rule)
    assert rule.enabled is False and saved["severity"] == "critical"
    assert saved["actions"][1] == first and saved["actions"][2]["integration_id"] == other["id"]

    assert chat.tool("update_rule", {"rule": "High CPU", "severity": "critical"})["error"] == "no_change"


def test_card_tells_that_a_rule_runs_commands(client, db_session: Session, org, owner, chat: Chat, device) -> None:
    _rule(client, org, owner, _definition(actions=[{"type": "alert"}, {"type": "command", "command": "reboot"}]))
    card = chat.propose("update_rule", {"rule": "High CPU", "for_minutes": 1})
    assert card["danger"] is True and fields_of(card)["Commands"].endswith("reboot")
    off = chat.propose("set_rule_enabled", {"rule": "High CPU", "enabled": False})
    assert off["danger"] is False
    chat.confirm(off)
    on = chat.propose("set_rule_enabled", {"rule": "High CPU", "enabled": True})
    assert on["danger"] is True and "Commands" in fields_of(on)


def test_update_keeps_what_the_card_does_not_name(client, db_session, org, owner, chat: Chat, device) -> None:
    ops, night = _channel(client, org, owner), _channel(client, org, owner, "Night")
    split = [{"type": "webhook", "integration_id": ops["id"], "on": [on]} for on in ("firing", "resolved")]
    _rule(client, org, owner, _definition(actions=[{"type": "alert", "severity": "critical"}, *split]))
    chat.confirm(chat.propose("update_rule", {"rule": "High CPU", "channels": ["Ops", "Night"], "severity": "info"}))
    db_session.expire_all()
    saved = RuleService(db_session).definition_of(db_session.scalar(select(Rule)))
    assert saved["severity"] == "info" and saved["actions"][0] == {"type": "alert"}
    assert saved["actions"][1:3] == split and saved["actions"][3]["integration_id"] == night["id"]


def test_large_limits_are_shown_in_full(client, org, owner, chat: Chat, db_session: Session, device) -> None:
    comparison = {"type": "comparison", "field": "cpu_percent", "operator": "gt", "value": 1073741824}
    _rule(client, org, owner, _definition(condition=comparison))
    card = chat.propose(
        "update_rule",
        {"rule": "High CPU", "for_minutes": 0, "conditions": [{"field": "cpu_percent", "value": 1073745000.5}]},
    )
    shown = fields_of(card)["Alert when"]
    assert "above 1073741824 →" in shown and shown.endswith("above 1073745000.5")


def test_the_same_condition_on_combined_devices_is_no_change(client, org, owner, chat: Chat, device) -> None:
    _rule(client, org, owner, _definition(scope={"type": "organization", "combine": "average"}))
    first = chat.propose("update_rule", {"rule": "High CPU", "conditions": [{"field": "cpu_percent", "value": 70}]})
    assert "average" in fields_of(first)["Compares"]
    chat.confirm(first)
    same = {"rule": "High CPU", "conditions": [{"field": "cpu_percent", "value": 70}]}
    assert chat.tool("update_rule", same)["error"] == "no_change"


def test_no_data_rule_on_a_stream_is_for_the_editor(client, org, owner, chat: Chat, device) -> None:
    absence = {"type": "absence", "duration": "5m", "streams": ["meteor.device.metrics"]}
    _rule(client, org, owner, _definition(condition=absence))
    assert chat.tool("update_rule", {"rule": "High CPU", "no_data_minutes": 10})["error"] == "use_rule_editor"


def test_turn_rule_off(client, db_session: Session, org, owner, chat: Chat, device) -> None:
    _rule(client, org, owner)
    assert chat.tool("set_rule_enabled", {"rule": "High CPU", "enabled": True})["error"] == "no_change"
    card = chat.propose("set_rule_enabled", {"rule": "High CPU", "enabled": False})
    assert chat.confirm(card)["status"] == "done"
    db_session.expire_all()
    assert db_session.scalar(select(Rule.enabled)) is False


# ---- alerts ---------------------------------------------------------------------------------


def test_acknowledge_alerts(client, db_session: Session, org, owner, chat: Chat, device) -> None:
    rule = _rule(client, org, owner)
    _send(client, _transition(rule, device, "firing", 1))
    alert_id = str(db_session.scalar(select(Alert.id)))
    card = chat.propose("acknowledge_alerts", {"alert_ids": [alert_id]})
    assert card["title"] == "Acknowledge 1 alert" and fields_of(card)["Alerts"] == "High CPU on edge-1"
    late = chat.propose("acknowledge_alerts", {"alert_ids": [alert_id]})
    assert chat.confirm(card)["status"] == "done"
    assert chat.tool("acknowledge_alerts", {"alert_ids": [alert_id]})["error"] == "no_change"

    _send(client, _transition(rule, device, "resolved", 1))
    assert chat.confirm(late)["error"] == "The alert is already resolved."


def test_silence_and_end_it(client, db_session: Session, org, owner, chat: Chat, device) -> None:
    _rule(client, org, owner)
    card = chat.propose("silence_alerts", {"rule": "High CPU", "device": "edge-1", "hours": 1.5, "comment": "Repair"})
    assert fields_of(card)["For"] == "90 minutes"
    chat.confirm(card)
    silence = db_session.scalar(select(AlertSilence))
    assert timedelta(minutes=89) < silence.ends_at - datetime.now(UTC) <= timedelta(minutes=90)

    card = chat.propose("end_silence", {"silence_id": str(silence.id)})
    assert fields_of(card)["Rule"] == "High CPU" and fields_of(card)["Device"] == "edge-1"
    client.delete(f"/api/v1/organizations/{org.id}/rules/{silence.rule_id}", headers=owner)
    late = chat.propose("end_silence", {"silence_id": str(silence.id)})
    assert fields_of(late)["Rule"] == "a deleted rule"
    assert chat.confirm(card)["status"] == "done"
    assert chat.tool("end_silence", {"silence_id": str(uuid.uuid4())})["error"] == "silence_not_found"
    assert db_session.scalar(select(NotificationIntegration)) is None
