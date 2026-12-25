"""Rules that watch several devices as one (scope.combine): one alert, no device."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.devices.models import DeviceGroup
from tests.test_rules import INTERNAL, _definition, _device, _org, _rule, _send, _transition
from tests.test_rules_security import _scoped


def test_a_rule_on_devices_as_one_has_one_alert_without_a_device(client: TestClient, db_session: Session) -> None:
    org, headers = _org(client, db_session)
    groups = [DeviceGroup(organization_id=org.id, name=n, slug=n.lower().replace(" ", "-")) for n in ("Hall A", "B")]
    db_session.add_all(groups)
    db_session.commit()
    hall, other = groups
    device = _device(db_session, org, device_group_id=hall.id)
    scope = {"type": "group", "group_id": str(hall.id), "combine": "total"}
    rule = _rule(client, org, headers, _definition(scope=scope))
    # A rule on a single device per alert keeps its device.
    plain = _rule(client, org, headers)
    _send(client, _transition(plain, device, "firing", 1))

    def item(transition: str, episode: int, **event) -> dict:
        key = f"{rule['id']}:{rule['id']}:{episode}:{transition}:a0"
        return {**_transition(rule, device, transition, episode, **event), "device_id": None, "idempotency_key": key}

    assert _send(client, item("firing", 1))[0]["status"] == "applied"
    assert _send(client, item("firing", 1))[0]["status"] == "duplicate"
    base = f"/api/v1/organizations/{org.id}"
    [alert] = client.get(f"{base}/rules/{rule['id']}/alerts", headers=headers).json()
    assert (alert["device_id"], alert["device_name"], alert["status"]) == (None, "Hall A (total)", "firing")
    found = client.get(f"{base}/alerts", headers=headers, params={"search": "hall a"}).json()
    assert [a["id"] for a in found] == [alert["id"]]
    summary = client.get(f"{base}/alerts/summary", headers=headers).json()
    assert (summary["firing"], summary["devices"]) == (2, 1)

    # Whoever sees the group sees its alert, others do not.
    inside = _scoped(client, db_session, org, hall, "in@example.com")
    outside = _scoped(client, db_session, org, other, "out@example.com")
    url = f"{base}/alerts/{alert['id']}"
    assert client.get(url, headers=inside).json()["device_name"] == "Hall A (total)"
    assert client.get(url, headers=outside).status_code == 404
    assert client.get(f"{base}/alerts", headers=outside).json() == []
    assert client.post(f"{url}/acknowledge", headers=outside).status_code == 404
    assert client.post(f"{url}/acknowledge", headers=inside).json()["status"] == "acknowledged"

    # The rule only covers their group, so they may hold its messages; not somebody else's.
    hold = {"rule_id": rule["id"], "ends_at": (datetime.now(UTC) + timedelta(hours=1)).isoformat()}
    assert client.post(f"{base}/alert-silences", headers=outside, json=hold).status_code == 403
    silence = client.post(f"{base}/alert-silences", headers=inside, json=hold)
    assert silence.status_code == 201 and client.get(url, headers=inside).json()["silenced"] is True
    assert client.delete(f"{base}/alert-silences/{silence.json()['id']}", headers=inside).status_code == 204

    # What the dispatcher asks: a name for the message, an audit entry, and no command.
    event = {**item("firing", 1), "action": {"type": "platform_event", "params": {}}}
    assert client.post("/internal/rules/platform-events", headers=INTERNAL, json=event).status_code == 204
    command = {**item("firing", 1), "action": {"type": "command", "command": "reboot"}}
    refused = client.post("/internal/rules/commands", headers=INTERNAL, json=command)
    assert refused.json()["error"]["code"] == "command_needs_device"
    integration = client.post(
        f"{base}/notification-integrations",
        headers=headers,
        json={"kind": "webhook", "name": "Hook", "url": "https://hooks.example.com/a"},
    ).json()
    body = {
        "organization_id": str(org.id),
        "integration_id": integration["id"],
        "rule_id": rule["id"],
        "device_id": None,
        "at": datetime.now(UTC).isoformat(),
    }
    listed = {**body, "devices": [{"device_id": None, "at": body["at"]}]}
    got = client.post("/internal/rules/deliveries", headers=INTERNAL, json=listed).json()
    assert got["device_name"] == "Hall A (total)" and got["devices"] == [{"name": "Hall A (total)", "silenced": False}]

    assert _send(client, item("resolved", 1, reason="condition_cleared"))[0]["status"] == "applied"
    assert client.get(url, headers=headers).json()["status"] == "resolved"
    # A new episode opens a new one; there is never a second active one.
    _send(client, item("firing", 2), item("firing", 3))
    rows = client.get(f"{base}/rules/{rule['id']}/alerts", headers=headers).json()
    assert [(a["episode"], a["status"]) for a in rows] == [(3, "firing"), (2, "resolved"), (1, "resolved")]
