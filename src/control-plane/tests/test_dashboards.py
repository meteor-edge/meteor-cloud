"""Dashboards: who may see and change them, and that panel data stays within device scope."""

from __future__ import annotations

import threading
import time
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.applications.dependencies import get_data_plane_api
from app.applications.models import Application
from app.audit.models import AuditEvent
from app.authorization.models import AccessBinding, ScopeType
from app.core.exceptions import AppError
from app.dashboards.metrics import describe
from app.dashboards.schemas import DashboardCreate
from app.dashboards.service import DashboardService, _bucket_for
from app.devices.models import Device, DeviceGroup
from app.identity.models import User
from app.tenancy.models import OrganizationRole
from tests.conftest import add_member, auth_header, create_org_with_owner, create_user

CPU = {"source": "device", "name": "cpu_percent"}


class _FakeDataPlane:
    """Every device named reports every metric, except the silent ones."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.catalog: list[dict] = []
        self.more = 0
        self.silent: set[str] = set()
        self.forgotten: set[str] = set()  # only the history knows them
        self.values: dict[str, float] = {}
        self.age = timedelta(minutes=1)

    def metric_catalog(self, *, organization_id, body):
        self.calls.append(("catalog", body))
        return {"metrics": self.catalog, "more": self.more}

    def metrics_latest(self, *, organization_id, body):
        self.calls.append(("latest", body))
        newest = datetime.fromisoformat(body["until"]) if "until" in body else datetime.now(UTC)
        at = (newest - self.age).isoformat().replace("+00:00", "Z")
        return {
            "values": [
                {"metric": i, "device_id": d, "value": self.values.get(d, 10.0) + i, "at": at}
                for i in range(len(body["metrics"]))
                for d in body["device_ids"]
                if d not in self.silent and ("until" in body or d not in self.forgotten)
            ]
        }

    def metrics_query(self, *, organization_id, body):
        self.calls.append(("query", body))
        point = {"t": body["start"], "avg": 5.0, "min": 1.0, "max": 9.0, "count": 3}
        if body["combine"]:
            point["devices"] = len(body["device_ids"])
        devices = [""] if body["combine"] else body["device_ids"]
        return {
            "bucket_seconds": 900,
            "series": [
                {"metric": i, "device_id": d, "points": [point]} for i in range(len(body["metrics"])) for d in devices
            ],
        }

    def metric_retention(self):
        self.calls.append(("retention", {}))
        return {"device_days": 730, "device_minute_days": 30, "app_days": 0}

    def last(self, kind: str) -> dict:
        return next(body for name, body in reversed(self.calls) if name == kind)


class _World:
    def __init__(self, client: TestClient, session: Session) -> None:
        self.client, self.session = client, session
        self.owner = create_user(session, email="owner@example.com", full_name="Olive Owner")
        self.org, _ = create_org_with_owner(session, self.owner)
        self.headers = auth_header(client, "owner@example.com")
        self.url = f"/api/v1/organizations/{self.org.id}"
        self.plane = _FakeDataPlane()
        client.app.dependency_overrides[get_data_plane_api] = lambda: self.plane

    def group(self, name: str) -> DeviceGroup:
        row = DeviceGroup(organization_id=self.org.id, name=name, slug=name.lower().replace(" ", "-"))
        self.session.add(row)
        self.session.commit()
        return row

    def device(self, name: str, group: DeviceGroup | None = None, org_id: uuid.UUID | None = None) -> str:
        row = Device(organization_id=org_id or self.org.id, name=name, device_group_id=group.id if group else None)
        self.session.add(row)
        self.session.commit()
        return str(row.id)

    def member(self, role: OrganizationRole, email: str, group: DeviceGroup | None = None) -> dict:
        membership = add_member(self.session, self.org, create_user(self.session, email=email), role)
        if group is not None:
            self.session.add(
                AccessBinding(membership_id=membership.id, scope_type=ScopeType.DEVICE_GROUP.value, scope_id=group.id)
            )
            self.session.commit()
        return auth_header(self.client, email)

    def data(self, panel: dict, headers: dict | None = None, **extra):
        body = {"panel": {"id": "p", "metrics": [CPU], **panel}, **extra}
        return self.client.post(f"{self.url}/dashboards/panel-data", headers=headers or self.headers, json=body)


@pytest.fixture
def world(client: TestClient, db_session: Session) -> _World:
    return _World(client, db_session)


@pytest.mark.parametrize(
    ("source", "name", "expected"),
    [
        ("app", "motor_temp_c", ("Motor temp", "°C")),
        ("app", "mem_used_pct", ("Mem used", "%")),
        ("app", "rpm", ("Rpm", "")),
        ("app", "c", ("C", "")),
        ("app", "phases.l1", ("Phases l1", "")),
        ("device", "cpu_percent", ("CPU usage", "%")),
        ("device", "app.nginx.cpu", ("nginx: CPU", "%")),
        ("device", "fan_speed_hz", ("Fan speed", "Hz")),
    ],
)
def test_metrics_get_readable_names(source: str, name: str, expected: tuple[str, str]) -> None:
    assert describe(source, name) == expected


def test_dashboard_lifecycle_and_conflicts(world: _World) -> None:
    device = world.device("press-1")
    panel = {"id": "a", "title": "CPU", "metrics": [CPU], "width": 2}
    created = world.client.post(
        f"{world.url}/dashboards",
        headers=world.headers,
        json={"name": "  Line 2 ", "panels": [panel], "default_device_id": device},
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["name"] == "Line 2" and body["version"] == 1 and body["default_device_id"] == device
    assert body["panels"][0]["type"] == "line" and body["panels"][0]["devices"]["mode"] == "dashboard"
    url = f"{world.url}/dashboards/{body['id']}"
    assert world.client.get(url, headers=world.headers).json() == body
    (listed,) = world.client.get(f"{world.url}/dashboards", headers=world.headers).json()
    assert listed["panel_count"] == 1 and listed["updated_by_name"] == "Olive Owner"

    change = {"name": "Line 3", "panels": body["panels"], "default_device_id": device, "version": 1}
    assert world.client.put(url, headers=world.headers, json=change).json()["version"] == 2
    stale = world.client.put(url, headers=world.headers, json=change)
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "dashboard_changed"

    # The dashboard outlives the device it opened with.
    world.session.delete(world.session.get(Device, uuid.UUID(device)))
    world.session.commit()
    assert world.client.get(url, headers=world.headers).json()["default_device_id"] is None

    assert world.client.delete(url, headers=world.headers).status_code == 204
    assert world.client.get(url, headers=world.headers).status_code == 404
    actions = set(world.session.scalars(select(AuditEvent.action).where(AuditEvent.resource_type == "dashboard")).all())
    assert actions == {"dashboard.create", "dashboard.update", "dashboard.delete"}


def test_two_dashboards_at_once_keep_to_the_limit(world: _World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.dashboards.service.MAX_DASHBOARDS", 1)
    record, first_waits = DashboardService._record, threading.Event()

    def slow_record(self, *args) -> None:
        first_waits.set()  # the first dashboard is written, not yet committed
        time.sleep(0.5)
        record(self, *args)

    monkeypatch.setattr(DashboardService, "_record", slow_record)
    bind, owner_id, org_id = world.session.get_bind(), world.owner.id, world.org.id
    outcomes: list[str] = []

    def create(name: str) -> None:
        with Session(bind) as session:
            service = DashboardService(session, data_plane=None)
            try:
                service.create_dashboard(
                    actor=session.get(User, owner_id), organization_id=org_id, payload=DashboardCreate(name=name)
                )
                outcomes.append("created")
            except AppError as exc:
                outcomes.append(exc.code)

    first = threading.Thread(target=create, args=("one",))
    first.start()
    assert first_waits.wait(5)
    create("two")
    first.join(5)
    assert sorted(outcomes) == ["created", "too_many_dashboards"]  # either may be noted first


def test_dashboard_permissions(world: _World) -> None:
    created = world.client.post(f"{world.url}/dashboards", headers=world.headers, json={"name": "A"}).json()
    url = f"{world.url}/dashboards/{created['id']}"
    viewer = world.member(OrganizationRole.VIEWER, "viewer@example.com")
    assert world.client.get(url, headers=viewer).status_code == 200
    assert world.client.post(f"{world.url}/dashboards", headers=viewer, json={"name": "B"}).status_code == 403
    assert world.client.put(url, headers=viewer, json={"name": "B", "version": 1}).status_code == 403
    assert world.client.delete(url, headers=viewer).status_code == 403
    operator = world.member(OrganizationRole.OPERATOR, "operator@example.com")
    assert world.client.put(url, headers=operator, json={"name": "B", "version": 1}).status_code == 200

    # Another organization's owner reaches neither the dashboard nor its data.
    other = create_user(world.session, email="other@example.com")
    other_org, _ = create_org_with_owner(world.session, other)
    stranger = auth_header(world.client, "other@example.com")
    assert world.client.get(url, headers=stranger).status_code == 404
    inside = f"/api/v1/organizations/{other_org.id}/dashboards/{created['id']}"
    assert world.client.get(inside, headers=stranger).status_code == 404
    assert world.client.delete(inside, headers=stranger).status_code == 404
    assert world.data({"devices": {"mode": "all"}}, headers=stranger).status_code == 404


@pytest.mark.parametrize(
    "panel",
    [
        {"metrics": []},
        {"metrics": [CPU] * 5},
        {"type": "number", "metrics": [CPU, CPU]},
        {"type": "pie"},
        {"id": "a b"},
        {"surprise": 1},
        {"devices": {"mode": "devices"}},
        {"devices": {"mode": "all", "device_group_id": str(uuid.uuid4())}},
        {"metrics": [{"source": "device", "name": "_snapshot"}]},
        {"metrics": [{"source": "device", "name": "a", "stream": "x.y"}]},
        {"metrics": [{"source": "app", "name": "rpm", "stream": "press.metrics"}]},
        {
            "metrics": [
                {"source": "app", "application_id": str(uuid.uuid4()), "name": "rpm", "stream": "meteor.device.metrics"}
            ]
        },
    ],
)
def test_bad_panels_are_refused(world: _World, panel: dict) -> None:
    body = {"name": "A", "panels": [{"id": "p", "metrics": [CPU], **panel}]}
    assert world.client.post(f"{world.url}/dashboards", headers=world.headers, json=body).status_code == 422
    assert world.data(panel).status_code == 422


def test_dashboard_rejects_repeated_panels_and_foreign_devices(world: _World) -> None:
    panel = {"id": "p", "metrics": [CPU]}
    post = lambda body: world.client.post(f"{world.url}/dashboards", headers=world.headers, json=body)  # noqa: E731
    assert post({"name": "A", "panels": [panel, panel]}).status_code == 422
    other_org, _ = create_org_with_owner(world.session, create_user(world.session, email="x@example.com"))
    foreign = world.device("foreign", org_id=other_org.id)
    assert post({"name": "A", "default_device_id": foreign}).status_code == 422
    # A foreign device named in a panel is saved as any unknown id is, and never answers data.
    shown = world.data({"devices": {"mode": "devices", "device_ids": [foreign]}})
    assert shown.status_code == 200 and shown.json()["devices_total"] == 0 and not shown.json()["series"]
    assert foreign not in world.plane.last("latest")["device_ids"]


def test_line_panel_follows_the_dashboard_device(world: _World) -> None:
    device = world.device("press-1")
    assert world.data({}).json()["error"]["code"] == "device_required"
    body = world.data({}, device_id=device, range="7d").json()
    assert body["bucket_seconds"] == 900 and body["devices_total"] == 1
    metric = {"label": "CPU usage", "unit": "%", "base_unit": "%", "application_name": "", "devices": 1}
    assert body["metrics"] == [{**metric, "aggregate": None, "highest": None, "lowest": None}]
    assert body["series"][0]["device_name"] == "press-1" and body["series"][0]["points"][0]["avg"] == 5.0
    query = world.plane.last("query")
    assert query["bucket"] == "1h" and query["combine"] is False and query["device_ids"] == [device]
    assert world.data({"unit": "pct"}, device_id=device).json()["metrics"][0]["unit"] == "pct"


def test_line_panel_shows_reporting_devices_up_to_the_limit(world: _World) -> None:
    ids = [world.device(f"press-{i:02}") for i in range(25)]
    world.plane.silent = {ids[0]}
    body = world.data({"devices": {"mode": "all"}}).json()
    assert (body["devices_total"], body["devices_reporting"], body["devices_shown"]) == (25, 24, 8)
    assert [s["device_name"] for s in body["series"]] == [f"press-{i:02}" for i in range(1, 9)]
    # Two metrics share the 8 lines.
    body = world.data(
        {"devices": {"mode": "all"}, "metrics": [CPU, {"source": "device", "name": "memory_percent"}]}
    ).json()
    assert body["devices_shown"] == 4 and len(body["series"]) == 8
    # Combined, every reporting device counts, and one that went quiet just before the start may still.
    body = world.data({"devices": {"mode": "all"}, "combine": True}).json()
    assert body["devices_shown"] == 24 and len(world.plane.last("query")["device_ids"]) == 25
    assert body["series"][0]["device_id"] is None


POWER = {"source": "device", "name": "power_kw"}
PLAIN = {"source": "device", "name": "reading"}


def test_a_dashboard_shows_a_group_as_one(world: _World) -> None:
    line = world.group("Line 1")
    a, b, c = (world.device(n, line) for n in ("Alpha", "beta", "Gamma"))
    world.device("elsewhere")
    world.plane.values = {a: 20.0, b: 90.0, c: 40.0}
    group = {"device_group_id": str(line.id)}

    body = world.data({}, **group).json()
    assert body["devices_total"] == 3 and len(body["series"]) == 1
    point = body["series"][0]["points"][0]
    assert body["metrics"][0]["aggregate"] == "average" and (point["min"], point["avg"], point["max"]) == (1, 5, 9)
    assert body["metrics"][0]["highest"] == {"device_id": b, "device_name": "beta", "value": 90.0}
    assert body["metrics"][0]["lowest"]["device_name"] == "Alpha"

    # Asked for something else, that is the line; it has no band.
    for show, line_at, number in (("highest", 9, 90), ("lowest", 1, 20)):
        point = world.data({}, show=show, **group).json()["series"][0]["points"][0]
        assert (point["min"], point["avg"], point["max"]) == (line_at,) * 3
        assert world.data({"type": "number"}, show=show, **group).json()["value"]["value"] == number
    each = world.data({}, show="each", **group).json()
    assert len(each["series"]) == 3 and each["metrics"][0]["aggregate"] is None
    # The person's choice wins over the panel's, which wins over what suits the metric.
    assert world.data({"aggregate": "lowest"}, **group).json()["metrics"][0]["aggregate"] == "lowest"
    assert world.data({"aggregate": "lowest"}, show="highest", **group).json()["metrics"][0]["aggregate"] == "highest"
    # All devices at once, and one device as before.
    assert world.data({}, all_devices=True).json()["devices_total"] == 4
    assert world.data({}, device_id=a, show="total").json()["metrics"][0]["aggregate"] is None


def test_totals_only_where_they_mean_something(world: _World) -> None:
    line = world.group("Line 1")
    ids = [world.device(n, line) for n in ("a", "b")]
    group = {"device_group_id": str(line.id)}
    world.plane.values = {ids[0]: 2.0, ids[1]: 3.0}
    # kW adds up by itself; % does not even when asked.
    body = world.data({"metrics": [POWER, CPU]}, show="total", **group).json()
    assert [m["aggregate"] for m in body["metrics"]] == ["total", "average"]
    assert [s["points"][0]["avg"] for s in body["series"]] == [10.0, 5.0]  # 5 on each of 2 devices
    body = world.data({"type": "number", "metrics": [POWER]}, range="1h", **group).json()
    assert body["metrics"][0]["aggregate"] == "total" and body["value"]["value"] == 5.0
    # Showing no unit hides the text only.
    body = world.data({"metrics": [POWER, CPU], "unit": ""}, show="total", **group).json()
    assert [(m["unit"], m["base_unit"], m["aggregate"]) for m in body["metrics"]] == [
        ("", "kW", "total"),
        ("", "%", "average"),
    ]
    # So does an unknown text. A unit we know wins: phase C of power_c is no temperature.
    phase = {"source": "device", "name": "power_c"}
    for metric, unit, expected in (
        (CPU, "pct", "average"),
        (POWER, "kW (AC)", "total"),
        (PLAIN, "°C", "average"),
        (phase, "kW", "total"),
    ):
        body = world.data({"metrics": [metric], "unit": unit, "aggregate": "total"}, **group).json()
        assert (body["metrics"][0]["unit"], body["metrics"][0]["aggregate"]) == (unit, expected)
    assert world.data({"metrics": [POWER], "unit": "kW (AC)"}, **group).json()["metrics"][0]["aggregate"] == "total"


def test_too_many_lines_keep_the_devices_that_stand_out(world: _World) -> None:
    ids = [world.device(f"press-{i:02}") for i in range(12)]
    world.plane.values = {d: float(i) for i, d in enumerate(ids)}
    body = world.data({}, all_devices=True, show="each").json()
    assert (body["devices_reporting"], body["devices_shown"]) == (12, 8)
    assert [s["device_name"] for s in body["series"]] == [f"press-{i:02}" for i in range(4, 12)]


def test_a_dashboard_opens_on_a_group(world: _World) -> None:
    line1, line2 = world.group("Line 1"), world.group("Line 2")
    device = world.device("press-1", line1)
    url = f"{world.url}/dashboards"
    body = {"name": "Line", "panels": [], "default_device_group_id": str(line1.id)}
    saved = world.client.post(url, headers=world.headers, json=body).json()
    assert saved["default_device_group_id"] == str(line1.id) and saved["default_all_devices"] is False
    both = world.client.post(url, headers=world.headers, json={**body, "default_device_id": device})
    assert both.status_code == 422
    gone = world.client.post(url, headers=world.headers, json={**body, "default_device_group_id": str(uuid.uuid4())})
    assert gone.status_code == 404
    assert world.data({}, device_id=device, all_devices=True).status_code == 422
    # Someone limited to another group renames it: the group they can't see stays.
    scoped = world.member(OrganizationRole.DEVELOPER, "scoped@example.com", line2)
    change = {**body, "name": "Renamed", "version": 1}
    assert world.client.put(f"{url}/{saved['id']}", headers=scoped, json=change).status_code == 200
    refused = world.client.post(url, headers=scoped, json=body)
    assert refused.status_code == 403
    change = {"name": "Line", "panels": [], "default_all_devices": True, "version": 2}
    after = world.client.put(f"{url}/{saved['id']}", headers=world.headers, json=change).json()
    assert after["default_device_group_id"] is None and after["default_all_devices"] is True
    # The metric list of a group.
    params = {"device_group_id": str(line1.id)}
    assert world.client.get(f"{world.url}/metrics", headers=world.headers, params=params).status_code == 200
    assert world.plane.last("catalog")["device_ids"] == [device]
    assert world.client.get(f"{world.url}/metrics", headers=scoped, params=params).status_code == 403


def test_number_and_table_panels(world: _World) -> None:
    a, b, c = world.device("Alpha"), world.device("beta"), world.device("Gamma")
    world.plane.values = {a: 20.0, b: 90.0, c: 40.0}
    body = world.data({"type": "number", "devices": {"mode": "all"}}).json()
    assert body["value"]["value"] == 50.0 and len(body["series"]) == 1
    # One device's number has its name, not "average of 1 device".
    one = world.data({"type": "number"}, device_id=b).json()
    assert one["value"]["value"] == 90.0 and [x["device_name"] for x in one["series"]] == ["beta"]
    table = {"type": "table", "devices": {"mode": "all"}, "metrics": [CPU, {"source": "device", "name": "load_1m"}]}
    rows = world.data(table).json()["rows"]
    assert [r["device_name"] for r in rows] == ["beta", "Gamma", "Alpha"]
    assert [v["value"] for v in rows[0]["values"]] == [90.0, 91.0]
    rows = world.data({**table, "sort": "lowest"}).json()["rows"]
    assert [r["device_name"] for r in rows] == ["Alpha", "Gamma", "beta"]
    world.plane.silent = {a, b, c}
    empty = world.data({"type": "number", "devices": {"mode": "all"}}).json()
    assert empty["value"] is None and empty["devices_reporting"] == 0 and empty["devices_total"] == 3


def test_daily_disk_sample_is_current_in_a_short_range(world: _World) -> None:
    device = world.device("press-1")
    world.plane.age = timedelta(hours=20)
    disk = {"type": "table", "metrics": [{"source": "device", "name": "disk_percent"}, CPU]}
    (row,) = world.data(disk, device_id=device, range="1h").json()["rows"]
    assert row["values"][0]["value"] == 10.0 and row["values"][1] is None


def test_panel_data_stays_within_device_scope(world: _World) -> None:
    line1, line2 = world.group("Line 1"), world.group("Line 2")
    mine, theirs, loose = world.device("mine", line1), world.device("theirs", line2), world.device("loose")
    headers = world.member(OrganizationRole.VIEWER, "scoped@example.com", line1)

    body = world.data({"devices": {"mode": "all"}}, headers).json()
    assert body["devices_total"] == 1 and world.plane.last("latest")["device_ids"] == [mine]
    body = world.data({"devices": {"mode": "devices", "device_ids": [mine, theirs, loose]}}, headers).json()
    assert [s["device_name"] for s in body["series"]] == ["mine"]
    calls = len(world.plane.calls)
    group = {"devices": {"mode": "group", "device_group_id": str(line2.id)}}
    assert world.data(group, headers).status_code == 403 and len(world.plane.calls) == calls
    assert world.data({}, headers, device_id=theirs).json()["devices_total"] == 0
    assert world.data(group).json()["series"][0]["device_name"] == "theirs"
    gone = {"devices": {"mode": "group", "device_group_id": str(uuid.uuid4())}}
    assert world.data(gone).json()["error"]["code"] == "device_group_not_found"

    # The metric list covers the same devices.
    assert world.client.get(f"{world.url}/metrics", headers=headers).status_code == 200
    assert world.plane.last("catalog")["device_ids"] == [mine]
    one = world.client.get(f"{world.url}/metrics", headers=headers, params={"device_id": theirs})
    assert one.status_code == 404

    # Saving keeps a default device the editor can't see, and refuses to set one.
    editor = world.member(OrganizationRole.OPERATOR, "editor@example.com", line1)
    row = world.client.post(
        f"{world.url}/dashboards", headers=world.headers, json={"name": "A", "default_device_id": theirs}
    ).json()
    url = f"{world.url}/dashboards/{row['id']}"
    kept = world.client.put(url, headers=editor, json={"name": "B", "default_device_id": theirs, "version": 1})
    assert kept.status_code == 200 and kept.json()["default_device_id"] == theirs
    refused = world.client.put(url, headers=editor, json={"name": "B", "default_device_id": loose, "version": 2})
    assert refused.status_code == 422


def _item(name: str, **extra) -> dict:
    return {
        "source": "device",
        "application_id": "",
        "application": "",
        "stream": "",
        "name": name,
        "devices": 2,
        "last_seen": "2026-12-25T10:00:00Z",
        **extra,
    }


def test_metric_list_is_named_and_searchable(world: _World) -> None:
    app = Application(organization_id=world.org.id, slug="press", name="Hydraulic press", permissions={})
    world.session.add(app)
    world.session.commit()
    stream = {"source": "app", "application": "press", "stream": "line.metrics"}
    world.plane.catalog = [
        _item("cpu_percent"),
        _item("motor_temp_c", **stream, application_id=str(app.id)),
        _item("motor_temp_c", **stream, application_id=str(uuid.uuid4())),
        _item("not a name", source="device"),
    ]

    def metrics(**params) -> dict:
        response = world.client.get(f"{world.url}/metrics", headers=world.headers, params=params)
        assert response.status_code == 200, response.text
        return response.json()

    body = metrics()
    assert [(m["label"], m["unit"], m["application_name"]) for m in body["metrics"]] == [
        ("CPU usage", "%", ""),
        ("Motor temp", "°C", "Hydraulic press"),
        ("Motor temp", "°C", "Removed app"),
    ]
    assert [m["name"] for m in metrics(search="cpu usage")["metrics"]] == ["cpu_percent"]  # the label
    assert len(metrics(search="hydraulic motor")["metrics"]) == 1  # the app's current name
    assert len(metrics(search="motor_temp")["metrics"]) == 2
    assert {m["source"] for m in metrics(source="app")["metrics"]} == {"app"}
    assert {m["source"] for m in metrics(source="device")["metrics"]} == {"device"}
    assert metrics(source="app", application_id=str(app.id))["metrics"][0]["label"] == "Motor temp"
    asked = world.plane.last("catalog")
    assert (asked["source"], asked["application_id"]) == ("app", str(app.id))
    assert metrics(application_id=str(uuid.uuid4()))["metrics"] == []
    assert metrics(limit=1)["more"] == 2
    calls = len(world.plane.calls)
    world.plane.more = 7
    assert metrics()["more"] == 7 and len(world.plane.calls) == calls + 1
    assert len(metrics(search="motor")["metrics"]) == 2  # asked twice, listed once
    assert world.plane.last("catalog")["search"] == "motor"


def test_without_the_data_plane(world: _World) -> None:
    world.client.app.dependency_overrides[get_data_plane_api] = lambda: None
    device = world.device("press-1")
    for response in (
        world.data({}, device_id=device),
        world.client.get(f"{world.url}/metrics", headers=world.headers),
    ):
        assert response.status_code == 503 and response.json()["error"]["code"] == "telemetry_unavailable"
    # Dashboards themselves can still be opened.
    assert world.client.get(f"{world.url}/dashboards", headers=world.headers).status_code == 200


def test_lines_come_in_order_of_device_name(world: _World) -> None:
    # Whatever order the data plane answers in: a line keeps its colour between loads.
    for name in ("press-3", "press-1", "press-2"):
        world.device(name)
    query = world.plane.metrics_query

    def reversed_query(**kwargs):
        answer = query(**kwargs)
        return {**answer, "series": answer["series"][::-1]}

    world.plane.metrics_query = reversed_query
    memory = {"source": "device", "name": "memory_percent"}
    body = world.data({"metrics": [CPU, memory], "devices": {"mode": "all"}}).json()
    assert [(s["metric"], s["device_name"]) for s in body["series"]] == [
        (m, f"press-{n}") for m in (0, 1) for n in (1, 2, 3)
    ]


def test_metrics_with_the_same_name_are_told_apart(world: _World) -> None:
    press, drill = (Application(organization_id=world.org.id, name=n, slug=n.lower()) for n in ("Press", "Drill"))
    world.session.add_all([press, drill])
    world.session.commit()
    world.device("line-1")

    def ref(app: Application, stream: str) -> dict:
        return {"source": "app", "application_id": str(app.id), "stream": stream, "name": "motor_temp_c"}

    panel = {"metrics": [ref(press, "a.main"), ref(press, "a.spare"), ref(drill, "a.main"), CPU]}
    body = world.data({**panel, "devices": {"mode": "all"}}).json()
    assert [m["label"] for m in body["metrics"]] == [
        "Motor temp (Press) a.main",
        "Motor temp (Press) a.spare",
        "Motor temp (Drill)",
        "CPU usage",
    ]


def test_a_number_is_shown_even_when_its_trend_fails(world: _World) -> None:
    world.device("press-1")

    def fail(**_kwargs):
        raise AppError("data_plane_error", "Too slow.", status_code=502)

    world.plane.metrics_query = fail
    number = world.data({"type": "number", "devices": {"mode": "all"}})
    assert number.status_code == 200 and number.json()["value"]["value"] == 10.0
    assert world.data({"type": "line", "devices": {"mode": "all"}}).status_code == 502


def test_no_database_connection_is_held_during_data_plane_calls(world: _World, db_session: Session) -> None:
    world.device("press-1")
    held = []
    for name in ("metric_catalog", "metrics_latest", "metrics_query", "metric_retention"):
        call = getattr(world.plane, name)

        def spy(call=call, **kwargs):
            held.append(db_session.in_transaction())
            return call(**kwargs)

        setattr(world.plane, name, spy)
    assert world.data({"devices": {"mode": "all"}}).status_code == 200
    assert world.client.get(f"{world.url}/metrics", headers=world.headers).status_code == 200
    assert world.client.get(f"{world.url}/metrics/retention", headers=world.headers).status_code == 200
    assert held == [False, False, False, False]


def test_a_chosen_range_reads_the_past(world: _World) -> None:
    device = world.device("press-1")
    body = world.data(
        {"type": "number"}, device_id=device, start="2026-11-01T00:00:00+01:00", end="2026-11-08T00:00:00+01:00"
    ).json()
    assert body["range"] is None and body["start"] == "2026-10-31T23:00:00Z" and body["end"] == "2026-11-07T23:00:00Z"
    assert body["value"]["at"] == "2026-11-07T22:59:00Z"
    latest, query = world.plane.last("latest"), world.plane.last("query")
    assert latest["since"] == query["start"] == "2026-10-31T23:00:00Z"
    assert latest["until"] == query["end"] == "2026-11-07T23:00:00Z"
    assert query["bucket"] == "1h"
    # A range that ends now takes the newest value there is.
    world.data({}, device_id=device)
    assert "until" not in world.plane.last("latest")


def test_a_chosen_range_never_ends_in_the_future(world: _World) -> None:
    device, now = world.device("press-1"), datetime.now(UTC)
    ends = {"start": (now - timedelta(hours=5)).isoformat(), "end": (now + timedelta(hours=5)).isoformat()}
    body = world.data({}, device_id=device, **ends).json()
    assert datetime.fromisoformat(body["end"]) <= datetime.now(UTC)
    ends["start"] = (now + timedelta(hours=1)).isoformat()
    refused = world.data({}, device_id=device, **ends)
    assert refused.status_code == 422 and refused.json()["error"]["code"] == "range_in_future"


def test_a_range_up_to_now_reads_the_history_only_for_silent_devices(world: _World) -> None:
    ids = [world.device("press-1"), world.device("press-2")]
    now = datetime.now(UTC)
    ends = {"start": (now - timedelta(days=300)).isoformat(), "end": (now + timedelta(hours=5)).isoformat()}
    panel = {"type": "table", "devices": {"mode": "all"}}
    world.data(panel, **ends)
    assert [("until" in body) for kind, body in world.plane.calls if kind == "latest"] == [False]
    # The newest values no longer hold a device that went silent long ago; its history does.
    world.plane.forgotten, world.plane.calls = {ids[1]}, []
    rows = world.data(panel, **ends).json()["rows"]
    assert {row["device_id"] for row in rows} == set(ids)
    newest, history = (body for kind, body in world.plane.calls if kind == "latest")
    assert "until" not in newest and "until" in history and history["device_ids"] == [ids[1]]


@pytest.mark.parametrize(
    "window",
    [
        {"start": "2026-11-01T00:00:00Z"},
        {"start": "2026-11-02T00:00:00Z", "end": "2026-11-01T00:00:00Z"},
        {"start": "2026-11-01T00:00:00", "end": "2026-11-02T00:00:00"},  # whose midnight?
        {"range": "7d", "start": "2026-11-01T00:00:00Z", "end": "2026-11-02T00:00:00Z"},
        {"start": "1926-11-01T00:00:00Z", "end": "2026-11-02T00:00:00Z"},
    ],
)
def test_bad_ranges_are_refused(world: _World, window: dict) -> None:
    assert world.data({}, device_id=world.device("press-1"), **window).status_code == 422


@pytest.mark.parametrize(
    ("days", "bucket"),
    [(1, "15m"), (3, "30m"), (7, "1h"), (15, "2h"), (30, "6h"), (180, "1d"), (181, "2d"), (730, "5d")],
)
def test_a_chart_has_a_readable_number_of_points(days: int, bucket: str) -> None:
    assert _bucket_for(timedelta(days=days)) == bucket


def test_metric_retention(world: _World) -> None:
    url = f"{world.url}/metrics/retention"
    # The data plane says 0 for "kept forever".
    assert world.client.get(url, headers=world.headers).json() == {
        "device_days": 730,
        "device_minute_days": 30,
        "app_days": None,
    }
    create_user(world.session, email="other@example.com")
    assert world.client.get(url, headers=auth_header(world.client, "other@example.com")).status_code == 404
