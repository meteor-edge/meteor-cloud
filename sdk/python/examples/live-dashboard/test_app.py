"""The dashboard's endpoints against a fake SDK client (no MeteorCloud needed)."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import app as dashboard
import pytest
from fastapi.testclient import TestClient

from meteorcloud import Bucket, Event, Page, PermissionDeniedError


def _event(i: int, data: dict) -> Event:
    t = datetime(2026, 12, 21, 18, 0, tzinfo=UTC) + timedelta(seconds=i)
    return Event(
        id=f"e{i}",
        stream="demo.metrics",
        kind="telemetry",
        type="demo.metrics",
        data=data,
        time=t,
        received_at=t,
        organization_id="org",
        device_id="dev-1" if i % 2 else None,
    )


class _Sub:
    def __init__(self, live: asyncio.Queue) -> None:
        self.live = live

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return None

    def __aiter__(self):
        return self

    async def __anext__(self):
        return await self.live.get()


class _Telemetry:
    def __init__(self) -> None:
        self.events = [_event(i, {"temperature": 20 + i, "power": 800, "ok": True, "mode": "eco"}) for i in range(5)]
        self.published: list[dict] = []
        self.backfilled: list = []
        self.refuse = False
        self.calls: list[tuple] = []
        self.live: asyncio.Queue = asyncio.Queue()

    async def query(self, stream, **kw):
        self.calls.append(("query", stream, kw))
        if self.refuse:
            raise PermissionDeniedError("no read permission on demo.metrics")
        if kw.get("order") == "desc":
            return Page(list(reversed(self.events))[: kw.get("limit", 100)], None)
        # Pages of 2, oldest first, so the export follows cursors.
        at = int(kw.get("cursor") or 0)
        rest = self.events[at : at + 2]
        return Page(rest, str(at + 2) if at + 2 < len(self.events) else None)

    async def query_all(self, stream, **kw):
        self.calls.append(("query_all", stream, kw))
        for event in self.events:
            yield event

    async def aggregate(self, stream, field, **kw):
        self.calls.append(("aggregate", stream, field, kw))
        return [
            Bucket(start=self.events[0].time, value=21.5, count=3),
            Bucket(start=self.events[1].time, value=None, count=0),
        ]

    async def subscribe(self, stream):
        return _Sub(self.live)

    async def publish(self, stream, data):
        self.published.append(data)

    async def publish_many(self, stream, items):
        self.backfilled.extend(items)


class _Client:
    def __init__(self) -> None:
        self.telemetry = _Telemetry()

    async def close(self):
        return None


@pytest.fixture
def fake(monkeypatch):
    monkeypatch.setattr(dashboard, "DEMO_INTERVAL", 0.01)
    client = _Client()
    dashboard.app.state.client = client
    with TestClient(dashboard.app) as http:
        yield http, client
    dashboard.app.state.client = None


def test_config_lists_numeric_fields_only(fake):
    http, client = fake
    client.telemetry.events[-1] = _event(4, {"temperature": 1, "temp °C": 2, "a.b": 3, "ok": True, "mode": "eco"})
    body = http.get("/api/config").json()
    assert body == {"stream": "demo.metrics", "fields": ["temperature"]}


def test_history_buckets_and_validation(fake):
    http, client = fake
    body = http.get("/api/history?field=power&minutes=360").json()
    assert body["bucket"] == "1m" and body["points"] == [{"t": "2026-12-21T18:00:00+00:00", "v": 21.5}]
    _, stream, field, kw = client.telemetry.calls[-1]
    assert (stream, field, kw["function"], kw["bucket"]) == ("demo.metrics", "power", "avg", "1m")
    assert http.get("/api/history?field=bad%20name").status_code == 422
    assert http.get("/api/history?field=power&minutes=1").status_code == 422


def test_export_csv_streams_raw_rows(fake):
    http, client = fake
    client.telemetry.events[2] = _event(2, {"temperature": "=HYPERLINK(1)", "power": 800})
    response = http.get("/api/export.csv?minutes=60&fields=temperature,missing")
    assert response.status_code == 200 and response.headers["content-type"].startswith("text/csv")
    assert response.headers["content-disposition"].startswith('attachment; filename="demo.metrics-')
    lines = response.text.strip().split("\n")
    assert lines[0] == "time,device_id,temperature,missing"
    assert lines[1] == "2026-12-21T18:00:00+00:00,,20," and lines[2] == "2026-12-21T18:00:01+00:00,dev-1,21,"
    assert lines[3] == "2026-12-21T18:00:02+00:00,,,"  # a string is never written: no formulas
    assert len(lines) == 6  # all 5 events, over 3 pages
    queries = [c[2] for c in client.telemetry.calls if c[0] == "query" and c[2].get("limit") == 1000]
    assert [q.get("cursor") for q in queries] == [None, "2", "4"]
    assert queries[0]["end"] - queries[0]["start"] == timedelta(minutes=60)
    # Every numeric field when none is named; names are checked.
    assert http.get("/api/export.csv").text.split("\n")[0] == "time,device_id,temperature,power"
    assert http.get("/api/export.csv?fields=%3Dcmd").status_code == 422


def test_export_cut_at_the_cap_and_refusal_is_a_502(fake, monkeypatch):
    http, client = fake
    monkeypatch.setattr(dashboard, "MAX_EXPORT_ROWS", 3)
    lines = http.get("/api/export.csv?fields=power").text.strip().split("\n")
    assert len(lines) == 5 and lines[-1] == "# cut at 3 rows: pick a shorter range for the rest"
    client.telemetry.refuse = True
    response = http.get("/api/export.csv?fields=power")
    assert response.status_code == 502 and "no read permission" in response.json()["detail"]


def test_password_protects_everything_but_healthz(fake, monkeypatch):
    http, _ = fake
    monkeypatch.setattr(dashboard, "PASSWORD", "s3cret")
    assert http.get("/healthz").status_code == 200
    for path in ("/", "/api/config", "/api/export.csv"):
        response = http.get(path)
        assert response.status_code == 401 and response.headers["www-authenticate"].startswith("Basic")
    assert http.get("/api/config", auth=("anyone", "wrong")).status_code == 401
    assert http.get("/api/config", auth=("anyone", "s3cret")).status_code == 200


def test_demo_publisher_and_live_fan_out(fake):
    http, client = fake
    hub: dashboard.LiveHub = dashboard.app.state.hub
    first, second = hub.listen(), hub.listen()
    hub.broadcast({"t": "x", "data": {"power": 1}})
    assert first.get_nowait() == second.get_nowait() == {"t": "x", "data": {"power": 1}}
    # A slow page drops its oldest message instead of blocking the others.
    for i in range(250):
        hub.broadcast({"n": i})
    assert first.qsize() == 200 and first.get_nowait() == {"n": 50}
    hub.leave(first)
    hub.leave(second)
    assert http.get("/healthz").json() == {"status": "ok"}
    # The demo publisher has sent readings with the three fields.
    deadline = datetime.now() + timedelta(seconds=2)
    while not client.telemetry.published and datetime.now() < deadline:
        http.get("/healthz")
    assert set(client.telemetry.published[0]) == {"temperature", "humidity", "power"}


def test_bucket_for():
    assert [dashboard.bucket_for(m) for m in (15, 60, 360, 1440, 10080)] == ["30s", "30s", "1m", "5m", "1h"]


def test_backfill_fills_only_an_empty_stream():
    client = _Client()
    asyncio.run(dashboard.demo_backfill(client, "demo.metrics", 60))
    assert client.telemetry.backfilled == []  # the stream already has messages
    client.telemetry.events = []
    asyncio.run(dashboard.demo_backfill(client, "demo.metrics", 60))
    sent = client.telemetry.backfilled
    assert len(sent) == 240 and sent[0].time < sent[-1].time
    assert set(sent[0].data) == {"temperature", "humidity", "power"}
