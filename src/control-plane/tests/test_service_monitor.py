"""The service monitor: uptime, past problems and alerts, also while the database is away."""

from __future__ import annotations

import contextlib
import json
import threading
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, delete, select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from app.adapters.alert_delivery import DirectAlertDelivery
from app.audit.models import AuditEvent
from app.core.config import Settings, get_settings
from app.core.secretbox import seal
from app.identity.models import User
from app.ports.alert_delivery import DeliveryError, ServiceMessage
from app.system_health.models import ServiceAlertChannel, ServiceIncident, ServiceMonitorState, ServiceUptimeHour
from app.system_health.monitor import ServiceMonitor, channel_context
from app.system_health.router import get_alert_delivery
from app.system_health.service import ServiceHealth, SystemHealthResponse

START = datetime(2026, 12, 25, 10, 30, tzinfo=UTC)
MINUTE = timedelta(minutes=1)


class Delivery:
    def __init__(self) -> None:
        self.sent: list[tuple[str, dict, ServiceMessage]] = []
        self.broken = False

    def can_email(self) -> bool:
        return False

    def send(self, kind, target, message) -> None:
        if self.broken:
            raise DeliveryError("The receiver could not be reached.")
        self.sent.append((kind, target, message))


class World:
    """A clock, services with a status, and the monitor of one API process."""

    def __init__(self, engine) -> None:
        self.engine = engine
        self.now = START
        self.status = {"control-plane": "working", "nats": "working"}
        self.delivery = Delivery()
        self.monitors: list[ServiceMonitor] = []
        self.monitor = self.process()

    def process(self) -> ServiceMonitor:
        settings = Settings(RULES_CONSOLE_URL="https://cloud.example.com/")
        monitor = ServiceMonitor(
            self.engine, settings=settings, check=self.check, delivery=self.delivery, now=lambda: self.now
        )
        self.monitors.append(monitor)
        return monitor

    def check(self) -> SystemHealthResponse:
        services = [
            ServiceHealth(key=key, name=key, technical_name="", description="", impact="", status=status)
            for key, status in self.status.items()
        ]
        return SystemHealthResponse(checked_at=self.now, services=services)

    def minutes(self, count: int, monitor: ServiceMonitor | None = None) -> None:
        for _ in range(count):
            (monitor or self.monitor).tick()
            self.now += MINUTE

    @property
    def events(self) -> list[str]:
        return [message.data["event"] for _, _, message in self.delivery.sent]


@pytest.fixture
def world(engine):
    own = create_engine(engine.url, poolclass=NullPool)
    tables = (ServiceUptimeHour, ServiceIncident, ServiceMonitorState, ServiceAlertChannel)

    def clean() -> None:
        with Session(own) as session:
            for table in tables:
                session.execute(delete(table))
            session.commit()

    clean()
    with Session(own) as session:
        channel = ServiceAlertChannel(kind="webhook", label="hooks.example.com", target_sealed=b"")
        session.add(channel)
        session.flush()
        target = json.dumps({"url": "https://hooks.example.com/x"})
        channel.target_sealed = seal(get_settings(), target, context=channel_context(channel.id))
        session.commit()
    result = World(own)
    yield result
    for monitor in result.monitors:
        monitor.close()
    clean()
    own.dispose()


def _all(world, model):
    with Session(world.engine) as session:
        return list(session.scalars(select(model)))


def test_alerts_once_when_a_service_fails_and_once_when_it_works_again(world) -> None:
    world.minutes(2)
    world.status["nats"] = "down"
    world.minutes(2)
    assert world.events == []  # a restart is not a problem yet
    world.minutes(5)
    assert world.events == ["service.failed"]
    _, target, message = world.delivery.sent[0]
    assert target == {"url": "https://hooks.example.com/x"}
    assert message.subject == "MeteorCloud (cloud.example.com): Measurement queue does not work"
    assert "since 25 Dec 10:32 UTC" in message.text
    assert "https://cloud.example.com/system-health" in message.text

    world.status["nats"] = "working"
    world.minutes(4)
    assert world.events == ["service.failed", "service.recovered"]
    assert "It did not work for 7 minutes." in world.delivery.sent[1][2].text
    (incident,) = _all(world, ServiceIncident)
    assert (incident.service_key, incident.started_at, incident.ended_at) == (
        "nats",
        START + 2 * MINUTE,
        START + 9 * MINUTE,
    )
    hours = {row.service_key: (row.working, row.total) for row in _all(world, ServiceUptimeHour)}
    assert hours == {"control-plane": (13, 13), "nats": (6, 13)}


def test_a_service_that_flickers_does_not_alert(world) -> None:
    for _ in range(4):
        world.status["nats"] = "problem"
        world.minutes(2)
        world.status["nats"] = "working"
        world.minutes(1)
    assert world.events == []


def test_switched_off_services_neither_count_nor_alert(world) -> None:
    world.status["nats"] = "down"
    world.minutes(3)
    world.status["nats"] = "off"
    world.minutes(5)
    assert world.events == ["service.failed"]
    assert _all(world, ServiceIncident)[0].ended_at == START + 3 * MINUTE
    assert {row.service_key: row.total for row in _all(world, ServiceUptimeHour)}["nats"] == 3


def test_goes_on_and_alerts_while_the_database_is_away(world, monkeypatch) -> None:
    world.minutes(1)
    world.status["postgres"] = "down"

    def refuse(*_args, **_kwargs):
        raise OperationalError("connect", {}, Exception("refused"))

    pid = world.monitor._lock.connection.dbapi_connection.info.backend_pid
    with world.engine.connect() as connection:  # what a database restart does
        connection.execute(text("SELECT pg_terminate_backend(:pid)"), {"pid": pid})
    monkeypatch.setattr(world.engine, "connect", refuse)
    world.minutes(4)
    assert world.events == ["service.failed"]
    monkeypatch.undo()
    world.status["postgres"] = "working"
    world.minutes(2)
    assert world.events == ["service.failed", "service.recovered"]
    assert len(_all(world, ServiceIncident)) == 1
    hours = {row.service_key: (row.working, row.total) for row in _all(world, ServiceUptimeHour)}
    assert hours == {"control-plane": (7, 7), "nats": (7, 7), "postgres": (2, 6)}


def test_an_undelivered_message_is_sent_later_and_in_order(world) -> None:
    world.delivery.broken = True
    world.status["nats"] = "down"
    world.minutes(4)
    world.status["nats"] = "working"
    world.minutes(2)
    world.delivery.broken = False
    world.minutes(2)
    assert world.events == ["service.failed", "service.recovered"]


def test_only_one_process_monitors_and_another_takes_over(world) -> None:
    second = world.process()
    world.status["nats"] = "down"
    for _ in range(3):
        world.monitor.tick()
        second.tick()
        world.now += MINUTE
    assert world.events == ["service.failed"]
    assert {row.total for row in _all(world, ServiceUptimeHour)} == {3}

    world.monitor.close()
    world.minutes(3, second)
    assert world.events == ["service.failed"]  # it knows the open incident
    world.status["nats"] = "working"
    world.minutes(2, second)
    assert world.events == ["service.failed", "service.recovered"]


def test_tells_afterwards_that_the_main_server_was_down(world) -> None:
    world.minutes(1)
    world.monitor.close()
    world.now = START + timedelta(minutes=40)
    world.minutes(1, world.process())
    assert world.events == ["service.recovered"]
    assert "It was not running from 25 Dec 10:30 UTC to 25 Dec 11:10 UTC (40 minutes)." in (
        world.delivery.sent[0][2].text
    )
    (incident,) = _all(world, ServiceIncident)
    assert (incident.service_key, incident.ended_at) == ("control-plane", world.now - MINUTE)
    rows = [row for row in _all(world, ServiceUptimeHour) if row.service_key == "control-plane"]
    assert (sum(r.working for r in rows), sum(r.total for r in rows)) == (2, 41)


def test_a_short_restart_is_not_an_outage(world) -> None:
    world.minutes(1)
    world.monitor.close()
    world.now += 3 * MINUTE
    world.minutes(1, world.process())
    assert world.events == []
    assert _all(world, ServiceIncident) == []


def test_a_restart_keeps_messages_that_wait(world) -> None:
    world.delivery.broken = True
    world.status["nats"] = "down"
    world.minutes(3)
    world.monitor.close()
    world.delivery.broken = False
    world.minutes(2, world.process())
    assert world.events == ["service.failed"]


def test_a_long_interval_is_not_an_outage(world) -> None:
    world.monitor._interval = timedelta(minutes=10)
    world.minutes(1)
    world.monitor.close()
    world.now += 8 * MINUTE
    second = world.process()
    second._interval = timedelta(minutes=10)
    world.minutes(1, second)
    assert world.events == []


def test_a_process_that_waited_for_the_lock_does_not_report_an_outage(world) -> None:
    second = world.process()
    world.minutes(1)
    world.now += timedelta(hours=2)  # the lock of a dead host was held that long
    world.monitor.close()
    world.minutes(1, second)
    assert world.events == []


def test_the_process_that_watched_the_outage_goes_first(world, monkeypatch) -> None:
    second = world.process()
    world.minutes(1)
    world.status["postgres"] = "down"
    pid = world.monitor._lock.connection.dbapi_connection.info.backend_pid
    with world.engine.connect() as connection:
        connection.execute(text("SELECT pg_terminate_backend(:pid)"), {"pid": pid})

    def refuse(*_args, **_kwargs):
        raise OperationalError("connect", {}, Exception("refused"))

    monkeypatch.setattr(world.engine, "connect", refuse)
    for _ in range(10):
        second.tick()
        world.minutes(1)
    monkeypatch.undo()
    world.status["postgres"] = "working"
    for _ in range(3):
        second.tick()
        world.minutes(1)
    assert world.events == ["service.failed", "service.recovered"]
    assert [row.service_key for row in _all(world, ServiceIncident)] == ["postgres"]


def test_a_database_that_hangs_does_not_stop_the_checks(world, monkeypatch) -> None:
    world.minutes(1)
    world.monitor._database_timeout = 0.05
    world.status["postgres"] = "down"
    answer = threading.Event()
    load = world.monitor._load_channels
    monkeypatch.setattr(world.monitor, "_load_channels", lambda: (answer.wait(10), load()))
    world.minutes(4)
    assert world.events == ["service.failed"]
    answer.set()
    world.monitor._database_call.join()
    world.monitor._database_timeout = 10
    world.minutes(1)
    hours = {row.service_key: (row.working, row.total) for row in _all(world, ServiceUptimeHour)}
    assert hours == {"control-plane": (6, 6), "nats": (6, 6), "postgres": (0, 5)}


def test_receivers_that_do_not_answer_do_not_hold_up_the_checks(world, monkeypatch) -> None:
    monkeypatch.setattr("app.system_health.monitor.SENDING_HEAD_START_SECONDS", 0.01)
    answer = threading.Event()
    send = world.delivery.send
    monkeypatch.setattr(world.delivery, "send", lambda *args: (answer.wait(10), send(*args))[1])
    world.status["nats"] = "down"
    world.minutes(8)
    assert {row.total for row in _all(world, ServiceUptimeHour)} == {8}
    answer.set()
    world.monitor._sender.join()
    world.minutes(1)
    world.monitor._sender.join()
    assert world.events == ["service.failed"]


def test_ends_the_problem_of_a_service_that_is_no_longer_used(world) -> None:
    world.status["redis"] = "down"
    world.minutes(3)
    del world.status["redis"]
    world.minutes(1)
    assert _all(world, ServiceIncident)[0].ended_at is not None


# --- API ---

BASE = "/api/v1/system"


@pytest.fixture
def auth_header(client) -> dict[str, str]:
    login = {"email": "ops@example.com", "password": "a-long-password-1"}
    assert client.post("/api/v1/auth/register", json={**login, "full_name": "Ops"}).status_code == 201
    token = client.post("/api/v1/auth/login", json=login).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def admin(client, auth_header, db_session) -> dict[str, str]:
    db_session.query(User).update({"is_superuser": True})
    db_session.commit()
    return auth_header


@pytest.fixture
def delivery(client):
    fake = Delivery()
    client.app.dependency_overrides[get_alert_delivery] = lambda: fake
    yield fake
    client.app.dependency_overrides.pop(get_alert_delivery, None)


def test_only_platform_admins(client, auth_header) -> None:
    for method, path in (
        ("GET", "/uptime"),
        ("GET", "/alert-channels"),
        ("POST", "/alert-channels"),
        ("DELETE", "/alert-channels/7d0a5b52-58f5-4f0b-9f07-1d9a3b7f4a10"),
        ("POST", "/alert-channels/7d0a5b52-58f5-4f0b-9f07-1d9a3b7f4a10/test"),
    ):
        assert client.request(method, BASE + path).status_code == 401
        body = {"kind": "email", "recipients": ["ops@example.com"]}
        assert client.request(method, BASE + path, headers=auth_header, json=body).status_code == 403


def test_uptime_per_day(client, admin, db_session) -> None:
    today = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
    yesterday = today - timedelta(days=1)
    db_session.add_all(
        [
            ServiceUptimeHour(service_key="nats", hour=yesterday, working=30, total=60),
            ServiceUptimeHour(service_key="nats", hour=today, working=99999, total=100000),
            ServiceIncident(
                id="7d0a5b52-58f5-4f0b-9f07-1d9a3b7f4a10", service_key="nats", started_at=yesterday, ended_at=today
            ),
        ]
    )
    db_session.commit()
    body = client.get(f"{BASE}/uptime?days=3", headers=admin).json()
    nats = next(s for s in body["services"] if s["key"] == "nats")
    assert [d["percent"] for d in nats["days"]] == [None, 50.0, 99.99]
    assert nats["days"][-1]["day"] == today.date().isoformat()
    assert next(s for s in body["services"] if s["key"] == "postgres")["percent"] is None
    assert [i["name"] for i in body["incidents"]] == ["Measurement queue"]


def test_alert_channels(client, admin, delivery, db_session) -> None:
    secret = "123456789:AAaaBBbbCCccDDddEEeeFFff"
    created = client.post(
        f"{BASE}/alert-channels", headers=admin, json={"kind": "telegram", "chat_id": "-100123", "secret": secret}
    )
    assert created.status_code == 201, created.text
    channel = created.json()
    assert channel["label"] == "Chat -100123"
    listed = client.get(f"{BASE}/alert-channels", headers=admin)
    assert listed.json()["email_available"] is False
    assert secret not in listed.text + created.text
    assert db_session.scalars(select(AuditEvent.action)).all()[-1] == "service_alert_channel.created"

    path = f"{BASE}/alert-channels/{channel['id']}"
    assert client.post(f"{path}/test", headers=admin).json() == {"delivered": True, "error": None}
    assert delivery.sent[0][1] == {"chat_id": "-100123", "secret": secret}
    delivery.broken = True
    assert client.post(f"{path}/test", headers=admin).json()["delivered"] is False
    assert client.delete(path, headers=admin).status_code == 204
    assert client.delete(path, headers=admin).status_code == 404


@pytest.mark.parametrize(
    "body",
    [
        {"kind": "webhook"},
        {"kind": "webhook", "url": "http://hooks.example.com"},
        {"kind": "slack", "url": "https://user:pass@hooks.example.com"},
        {"kind": "email", "recipients": ["a@example.com\r\nBcc: b@example.com"]},
        {"kind": "telegram", "chat_id": "1", "secret": "../../evil"},
    ],
)
def test_refuses_channels_that_cannot_work(client, admin, body) -> None:
    assert client.post(f"{BASE}/alert-channels", headers=admin, json=body).status_code == 422


# --- Delivery ---


@pytest.mark.parametrize("url", ["https://127.0.0.1/x", "https://localhost/x", "https://169.254.169.254/latest"])
def test_never_calls_private_addresses(url) -> None:
    with pytest.raises(DeliveryError, match="public"):
        DirectAlertDelivery(Settings()).send("webhook", {"url": url}, ServiceMessage("s", "t"))


def test_email_needs_a_mail_server_and_encryption() -> None:
    message, target = ServiceMessage("s", "t"), {"recipients": ["ops@example.com"]}
    with pytest.raises(DeliveryError, match="no mail server"):
        DirectAlertDelivery(Settings()).send("email", target, message)
    settings = Settings(
        RULES_SMTP_HOST="127.0.0.1", RULES_SMTP_FROM="a@example.com", RULES_SMTP_TLS="none", RULES_SMTP_USERNAME="u"
    )
    with pytest.raises(DeliveryError, match="without encryption"):
        DirectAlertDelivery(settings).send("email", target, message)


def test_email_is_sent() -> None:
    import socketserver

    received: list[str] = []

    class Handler(socketserver.StreamRequestHandler):
        def handle(self) -> None:
            self.wfile.write(b"220 test\r\n")
            while line := self.rfile.readline().decode():
                command = line.strip().upper()
                if "gone@" in line:
                    self.wfile.write(b"550 no such user\r\n")
                elif command == "DATA":
                    self.wfile.write(b"354 go\r\n")
                    while (line := self.rfile.readline().decode()) != ".\r\n":
                        received.append(line.strip())
                    self.wfile.write(b"250 ok\r\n")
                elif command == "QUIT":
                    self.wfile.write(b"421 too busy\r\n")
                    return
                else:
                    self.wfile.write(b"250 ok\r\n")

    with socketserver.TCPServer(("127.0.0.1", 0), Handler) as server:
        threading.Thread(target=server.handle_request, daemon=True).start()
        settings = Settings(
            RULES_SMTP_HOST="127.0.0.1",
            RULES_SMTP_PORT=str(server.server_address[1]),
            RULES_SMTP_FROM="MeteorCloud <alerts@example.com>",
            RULES_SMTP_TLS="none",
        )
        target = {"recipients": ["ops@example.com", "gone@example.com"]}
        remark = DirectAlertDelivery(settings).send("email", target, ServiceMessage("Queue is down", "What now"))
    assert remark == "The mail server refused gone@example.com."  # sent once, not again for the others
    assert "Subject: Queue is down" in received and "What now" in received


@pytest.mark.parametrize("name", ["RULES_SMTP_TLS", "RULES_SMTP_PORT"])
def test_a_wrong_mail_setting_only_stops_email(name) -> None:
    values = {"RULES_SMTP_HOST": "127.0.0.1", "RULES_SMTP_FROM": "a@example.com", name: "maybe"}
    with pytest.raises(DeliveryError):
        DirectAlertDelivery(Settings(**values)).send(
            "email", {"recipients": ["b@example.com"]}, ServiceMessage("s", "t")
        )


def test_telegram_uses_the_installations_bot_api_server(monkeypatch) -> None:
    calls = []

    @contextlib.contextmanager
    def post(url, **options):
        calls.append((url, options["allowed_private_hosts"]))
        yield SimpleNamespace(status=200)

    monkeypatch.setattr("app.adapters.alert_delivery.guarded_post", post)
    target = {"chat_id": "1", "secret": "123:abc"}
    for value in ("", "http://telegram.internal:8081/"):
        DirectAlertDelivery(Settings(RULES_TELEGRAM_API_URL=value)).send("telegram", target, ServiceMessage("s", "t"))
    assert calls == [
        ("https://api.telegram.org/bot123:abc/sendMessage", frozenset()),
        ("http://telegram.internal:8081/bot123:abc/sendMessage", frozenset({"telegram.internal"})),
    ]
