"""A rule being written, compared with what devices report now."""

from __future__ import annotations

import sys
import uuid
from datetime import UTC, datetime, timedelta
from itertools import product

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.applications.dependencies import get_data_plane_api
from app.applications.models import Application
from app.core.config import get_settings
from app.core.exceptions import AppError
from app.devices.models import Device
from app.rules.check import _together
from app.tenancy.models import OrganizationRole
from tests.test_dashboards import _World as _Dashboards


def _iso(age: timedelta) -> str:
    return (datetime.now(UTC) - age).isoformat().replace("+00:00", "Z")


class _Plane:
    """latest: device -> value. history: device -> values, one per hour, the newest a minute ago."""

    def __init__(self) -> None:
        self.latest: dict[str, float] = {}
        self.history: dict[str, list[float]] = {}
        self.calls: list[tuple[str, dict]] = []
        self.broken = False
        self.silent = ""  # reported earlier today, not in the last hour

    def last(self, kind: str) -> dict:
        return next(body for name, body in reversed(self.calls) if name == kind)

    def _record(self, kind: str, body: dict) -> None:
        self.calls.append((kind, body))
        if self.broken:
            raise AppError("data_plane_unreachable", "down", status_code=502)

    def metrics_latest(self, *, organization_id, body):
        self._record("latest", body)
        found = [d for d in body["device_ids"] if d in self.latest]
        return {
            "values": [{"metric": 0, "device_id": d, "value": self.latest[d], "at": _iso(timedelta(0))} for d in found]
        }

    def metrics_window(self, *, organization_id, body):
        self._record("window", body)
        hours = (datetime.now(UTC) - datetime.fromisoformat(body["since"])).total_seconds() / 3600
        out = []
        for m, d in product(range(len(body["metrics"])), body["device_ids"]):
            if d == self.silent and hours < 2:
                continue
            values = self.history.get(d, [])[-max(1, int(hours) + 1) :]
            if values:
                out.append(
                    {
                        "metric": m,
                        "device_id": d,
                        "first": values[0],
                        "last": values[-1],
                        "first_at": _iso(timedelta(hours=len(values) - 1)),
                        "last_at": _iso(timedelta(0)),
                        "avg": sum(values) / len(values),
                        "min": min(values),
                        "max": max(values),
                        "count": len(values),
                    }
                )
        return {"values": out}


class _World(_Dashboards):
    def __init__(self, client: TestClient, session: Session) -> None:
        super().__init__(client, session)
        self.plane = _Plane()
        client.app.dependency_overrides[get_data_plane_api] = lambda: self.plane

    def report(
        self, readings: dict[str, float | None], field: str = "cpu_percent", age: timedelta = timedelta(0)
    ) -> None:
        """What the devices' own metrics said last."""
        for id_, value in readings.items():
            device = self.session.get(Device, uuid.UUID(id_))
            device.mqtt_metrics = {**(device.mqtt_metrics or {}), field: value}
            device.mqtt_metrics_at = datetime.now(UTC) - age
        self.session.commit()

    def check(self, *conditions: dict, headers: dict | None = None, **over):
        body = {"scope": {"type": "organization"}, "conditions": list(conditions), **over}
        return self.client.post(f"{self.url}/rules/check", headers=headers or self.headers, json=body)


@pytest.fixture
def world(client: TestClient, db_session: Session) -> _World:
    return _World(client, db_session)


CPU = {"field": "cpu_percent", "operator": "gt", "value": 80}


def test_says_which_devices_would_alert_now(world: _World) -> None:
    line = world.group("Line 1")
    a, b, c = (world.device(n, line) for n in ("press-1", "press-2", "press-3"))
    other = world.device("oven")
    world.report({a: 40, b: 85, c: 97, other: 99})
    world.report({world.device("press-4", line): 99}, age=timedelta(hours=2))  # too old to be now
    scope = {"type": "group", "group_id": str(line.id)}
    body = world.check(CPU, scope=scope).json()
    assert (body["devices_total"], body["devices_reporting"], body["alerting"]) == (4, 3, 2)
    assert [d["device_name"] for d in body["devices"]] == ["press-3", "press-2"]  # the worst first
    [condition] = body["conditions"]
    assert (condition["label"], condition["unit"]) == ("CPU usage", "%")
    assert condition["highest"] == {"device_id": c, "device_name": "press-3", "value": 97}
    assert condition["lowest"]["device_name"] == "press-1"
    # Below a limit, the lowest is the worst.
    assert (
        world.check({**CPU, "operator": "lt", "value": 90}, scope=scope).json()["devices"][0]["device_name"]
        == "press-1"
    )
    # Without a limit yet, or for a device that is silent, there is still something to say.
    body = world.check({**CPU, "value": None}, scope=scope).json()
    assert body["alerting"] is None and body["conditions"][0]["highest"]["value"] == 97
    # Only the devices: no metric chosen yet.
    assert world.check(scope=scope).json()["devices_total"] == 4
    # An unfinished range says nothing.
    between = {**CPU, "operator": "between", "value": 50}
    assert world.check(between, scope=scope).json()["alerting"] is None
    assert world.check({**between, "max": 90}, scope=scope).json()["alerting"] == 1


def test_conditions_go_together(world: _World) -> None:
    a, b = world.device("a"), world.device("b")
    world.report({a: 50, b: 90})
    world.report({a: 50, b: 90}, "memory_percent")
    high, low = CPU, {**CPU, "field": "memory_percent", "operator": "lt", "value": 60}
    assert world.check(high, low).json()["alerting"] == 0
    assert world.check(high, low, match="any").json()["alerting"] == 2
    # Silence can't be told from stored values.
    assert world.check(high, {"kind": "absence", "window": "5m"}).json()["alerting"] is None


def test_a_reading_that_came_in_an_earlier_message_still_counts(world: _World) -> None:
    a, b = world.device("a"), world.device("b")
    world.report({a: 50})
    world.report({b: 1}, "load_1m")  # b's last message lacks the CPU
    world.report({b: None}, "temperature_c")  # as a snapshot without it is stored
    world.plane.latest = {a: 99, b: 90}
    body = world.check(CPU).json()
    assert (body["alerting"], body["devices"][0]["device_name"]) == (1, "b")
    assert world.plane.last("latest")["device_ids"] == [b]
    assert world.check({**CPU, "field": "temperature_c"}).json()["alerting"] == 2
    world.plane.broken = True  # what was said last has to do
    assert world.check(CPU).json()["alerting"] == 0


def test_says_nothing_when_app_data_does_not_reach_the_engine(world: _World, monkeypatch: pytest.MonkeyPatch) -> None:
    app = Application(organization_id=world.org.id, slug="meter", name="Meter", permissions={})
    world.session.add(app)
    world.session.commit()
    world.plane.latest = {world.device("a"): 90}
    asked = {"scope": {"type": "organization", "application_id": str(app.id)}, "streams": ["meter.metrics"]}
    body = world.check({**CPU, "field": "power_kw"}, **asked).json()
    assert body["alerting"] is None and body["conditions"][0]["highest"]["value"] == 90
    monkeypatch.setattr(get_settings(), "rules_app_events", True)
    assert world.check({**CPU, "field": "power_kw"}, **asked).json()["alerting"] == 1


@pytest.mark.parametrize(
    ("function", "value"),
    [("avg", 2.0), ("min", 1), ("max", 3), ("sum", 6), ("count", 3), ("delta", 2), ("rate", 2 / 7200)],
)
def test_over_a_window(world: _World, function: str, value: float) -> None:
    device = world.device("a")
    world.plane.history = {device: [9, 1, 2, 3]}
    condition = {"kind": "aggregate", "field": "load_1m", "function": function, "window": "2h", "value": value - 1e-3}
    body = world.check(condition).json()
    assert body["conditions"][0]["highest"]["value"] == pytest.approx(value, rel=1e-3)
    assert body["alerting"] == 1


def test_windows_say_what_the_engine_would(world: _World) -> None:
    a, b = world.device("a"), world.device("b")
    world.device("never reported")
    world.plane.history = {a: [5], b: [1, 2, 3]}
    window = {"kind": "aggregate", "field": "load_1m", "operator": "lt", "value": 1, "window": "1m"}
    # One reading has not changed.
    body = world.check({**window, "function": "delta"}).json()
    assert body["alerting"] == 0 and body["conditions"][0]["highest"] is None
    # Silent for a minute after reporting today: 0 readings.
    world.plane.silent = a
    body = world.check({**window, "function": "count"}).json()
    assert [d["device_name"] for d in body["devices"]] == ["a"]
    # One disk sample a day is stored: nothing to say about five minutes of it.
    body = world.check({**window, "function": "avg", "field": "disk_percent"}).json()
    assert body["alerting"] is None and not body["conditions"][0]["checked"]


def test_streams_of_one_rule_share_the_window(world: _World) -> None:
    a = world.device("a")
    world.plane.history = {a: [95, 40]}
    scope = {"type": "organization", "application_id": str(uuid.uuid4())}
    condition = {"kind": "aggregate", "field": "temp", "function": "sum", "operator": "gt", "value": 1, "window": "2h"}
    body = world.check(condition, scope=scope, streams=["line1.metrics", "line2.metrics"]).json()
    assert body["conditions"][0]["highest"]["value"] == 270


def test_app_metrics_and_running_totals(world: _World) -> None:
    row = Application(organization_id=world.org.id, slug="meter", name="Meter", permissions={})
    world.session.add(row)
    world.session.commit()
    app = str(row.id)
    a, b = world.device("a"), world.device("b")
    world.plane.latest = {a: 64, b: 71}
    world.plane.history = {a: [60, 61, 64], b: [70, 70, 71]}
    scope = {"type": "organization", "application_id": app}
    energy = {"field": "energy_kwh", "operator": "gt", "value": 70}

    def total(condition: dict = energy) -> bool:
        return world.check(condition, scope=scope, streams=["meter.metrics"]).json()["conditions"][0]["running_total"]

    assert total()
    wire = world.plane.calls[0][1]["metrics"]
    assert wire == [{"source": "app", "application_id": app, "stream": "meter.metrics", "name": "energy_kwh"}]
    assert not total({**energy, "operator": "lt"})
    assert not total({**energy, "kind": "aggregate", "function": "delta", "window": "1h"})
    assert not total({**energy, "field": "power_kw"})  # three hours of rising say little
    world.plane.history[a] = [float(n) for n in range(5, 29)]
    assert total({**energy, "field": "litres"})  # a day of it says enough
    world.plane.history[a][20] = 0
    assert not total()

    # Any app by stream name: stored values can't answer, and nothing fails.
    body = world.check(energy, streams=["meter.metrics"]).json()
    assert body["alerting"] is None and body["conditions"][0]["highest"] is None


def test_stays_inside_what_the_member_may_see(world: _World) -> None:
    line = world.group("Line 1")
    mine, other = world.device("mine", line), world.device("other")
    world.report({mine: 90, other: 99})
    world.plane.history = {mine: [90], other: [99]}
    average = {**CPU, "kind": "aggregate", "function": "avg", "window": "5m"}
    member = world.member(OrganizationRole.VIEWER, "viewer@example.com", line)
    body = world.check(CPU, headers=member).json()
    assert body["devices_total"] == 1 and [d["device_name"] for d in body["devices"]] == ["mine"]
    assert world.check(average, headers=member).json()["alerting"] == 1
    assert world.plane.calls[-1][1]["device_ids"] == [mine]

    world.plane.broken = True
    assert world.check(CPU).json()["alerting"] == 2
    body = world.check(average).json()
    assert body["devices_total"] == 2 and body["alerting"] is None
    assert world.check(CPU, scope={"type": "group"}).status_code == 422
    assert world.check({**CPU, "kind": "aggregate", "window": "2d"}).status_code == 422
    assert world.check(CPU, scope={"type": "device", "device_ids": [str(uuid.uuid4())]}).json()["devices_total"] == 0


def test_devices_watched_as_one(world: _World) -> None:
    hall = world.group("Hall A")
    a, b = (world.device(n, hall) for n in ("press-1", "press-2"))
    late = world.device("press-3", hall)
    world.report({a: 40, b: 70})
    world.report({late: 100}, age=timedelta(minutes=20))  # the engine leaves it out as well
    scope = {"type": "group", "group_id": str(hall.id), "combine": "average"}
    body = world.check({**CPU, "value": 50}, scope=scope).json()
    [condition] = body["conditions"]
    assert (condition["combined"], condition["devices"], condition["adds_up"]) == (55, 2, False)
    assert (body["alerting"], body["devices"]) == (1, [])
    assert world.check({**CPU, "value": 60}, scope=scope).json()["alerting"] == 0
    # Two conditions are met by the shared values, not each by some device.
    both = [{**CPU, "value": 50}, {**CPU, "operator": "lt", "value": 50}]
    assert world.check(*both, scope=scope).json()["alerting"] == 0

    total = {**scope, "combine": "total"}
    world.plane.history = {a: [10, 20], b: [100, 104]}
    window = {"kind": "aggregate", "field": "power_kw", "operator": "gt", "value": 100, "window": "1h"}
    app = Application(organization_id=world.org.id, slug="press", name="Press", permissions={})
    world.session.add(app)
    world.session.commit()
    asked = {"scope": {**total, "application_id": str(app.id)}, "streams": ["press.metrics"]}
    [condition] = world.check({**window, "function": "avg"}, **asked).json()["conditions"]
    assert (condition["combined"], condition["adds_up"]) == (117, True)
    # One is silent in the window, not for long enough to be left out.
    world.plane.history, world.plane.latest = {b: [100, 104]}, {a: 40, b: 104}
    [condition] = world.check({**window, "function": "avg"}, **asked).json()["conditions"]
    assert condition["combined"] == 142
    world.plane.history = world.plane.latest = {}
    assert world.check({**window, "function": "avg"}, **asked).json()["alerting"] is None  # nobody knows
    unknown = {**CPU, "field": "temperature_c"}
    known = [world.check({**CPU, "value": v}, unknown, scope=scope, match="any").json()["alerting"] for v in (50, 60)]
    assert known == [1, None]
    # The highest total is not the total of the highest values.
    [condition] = world.check({**window, "function": "max"}, **asked).json()["conditions"]
    assert (condition["checked"], condition["combined"]) == (False, None)
    assert world.check(CPU, scope={**scope, "combine": "highest"}).status_code == 422


def test_together_is_never_infinite() -> None:
    assert _together([1.7e308, 1.7e308], average=True) == 1.7e308
    assert _together([1.7e308, 1.7e308], average=False) == sys.float_info.max
