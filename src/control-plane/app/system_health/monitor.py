"""Checks every service each minute: keeps uptime and past problems, and sends alerts.

One API process does it, chosen with a database lock. It keeps its state in memory and goes
on while the database is down, so that outage is alerted and recorded as well. What nothing
inside the installation can notice is the main server itself being down; that is recorded
and told once it runs again.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import Connection, Engine, create_engine, delete, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from app.core.config import Settings
from app.core.secretbox import SecretBoxError, unseal
from app.ports.alert_delivery import AlertDelivery, DeliveryError, ServiceMessage
from app.system_health.catalog import SERVICES
from app.system_health.models import ServiceAlertChannel, ServiceIncident, ServiceMonitorState, ServiceUptimeHour
from app.system_health.service import ServiceHealth, SystemHealthResponse

logger = logging.getLogger(__name__)

MAIN_SERVER = "control-plane"
# A restart or an update takes a service away for a moment; that is not a problem to wake anyone for.
FAILED_CHECKS_BEFORE_ALERT = 3
WORKING_CHECKS_BEFORE_ALL_CLEAR = 2
# Checks missing for longer than this: the main server was not running.
MAIN_SERVER_GAP = timedelta(minutes=5)
KEEP = timedelta(days=90)
# A message that cannot be delivered is tried again each minute, this many times.
DELIVERY_ATTEMPTS = 60
DATABASE_TIMEOUT_SECONDS = 15.0
SENDING_HEAD_START_SECONDS = 10.0
# Checks a process that found the database away waits before it may become the chosen one.
STAND_BACK_CHECKS = 3
# Fixed pg advisory lock key ("health" in ASCII).
LOCK_KEY = 0x6865616C7468

_BY_KEY = {service.key: service for service in SERVICES}


def channel_context(channel_id: uuid.UUID) -> str:
    return f"service-alert-channel:{channel_id}"


@dataclass
class _Incident:
    id: uuid.UUID
    started_at: datetime
    ended_at: datetime | None = None


@dataclass
class _Service:
    failed: int = 0
    worked: int = 0
    since: datetime | None = None  # first check of the current run of failed or working checks
    incident: _Incident | None = None


@dataclass(eq=False)
class _Waiting:
    channel_id: uuid.UUID
    message: ServiceMessage
    attempts: int = DELIVERY_ATTEMPTS


@dataclass
class _Pending:
    """What still has to be written or sent; survives a database or network that is away."""

    hours: dict[tuple[str, datetime], list[int]] = field(default_factory=dict)
    incidents: dict[uuid.UUID, tuple[str, _Incident]] = field(default_factory=dict)
    messages: list[_Waiting] = field(default_factory=list)


class _DatabaseHangsError(SQLAlchemyError):
    """The database took a question and does not answer it."""


class ServiceMonitor:
    def __init__(
        self,
        engine: Engine,
        *,
        settings: Settings,
        check: Callable[[], SystemHealthResponse],
        delivery: AlertDelivery,
        interval: timedelta = timedelta(minutes=1),
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        database_timeout: float = DATABASE_TIMEOUT_SECONDS,
    ) -> None:
        self._engine = engine
        self._settings = settings
        self._check = check
        self._delivery = delivery
        self._interval = interval
        self._now = now
        self._database_timeout = database_timeout
        self._running_since = self._checked_at = now()
        self._stand_back = 0
        self._lock: Connection | None = None
        self._database_call: threading.Thread | None = None
        self._sender: threading.Thread | None = None
        # Guards _pending, which the database call and the sender change from their own threads.
        self._guard = threading.Lock()
        self._reset()

    def _reset(self) -> None:
        self._loaded = False
        self._services: dict[str, _Service] = {}
        self._pending = _Pending()
        self._channels: list[tuple[uuid.UUID, str, dict[str, Any]]] = []
        self._cleaned: datetime | None = None

    def tick(self) -> None:
        database = True
        try:
            if not self._with_database(self._prepare):
                if self._loaded:
                    self._with_database(lambda: self._save(leaving=True))
                self._reset()
                return
        except SQLAlchemyError as exc:
            if not self._loaded:
                return  # another process may be the chosen one
            database = False
            logger.warning("Service monitor goes on without the database: %s", type(exc).__name__)
        results = self._check().services
        with self._guard:
            self._observe(results)
        self._start_sending()
        if database:
            try:
                self._with_database(self._save)
            except SQLAlchemyError as exc:
                logger.warning("Service uptime could not be saved, trying again: %s", type(exc).__name__)

    def close(self) -> None:
        if self._lock is not None:
            with contextlib.suppress(SQLAlchemyError):
                self._lock.invalidate()  # closes the connection, which gives the lock back
                self._lock.close()
            self._lock = None

    def _with_database(self, call: Callable[[], Any]) -> Any:
        """Run ``call`` with a deadline: a database that hangs must not stop the checks."""
        if self._database_call is not None and self._database_call.is_alive():
            raise _DatabaseHangsError
        result: list[Any] = []
        failure: list[Exception] = []

        def run() -> None:
            try:
                result.append(call())
            except Exception as exc:
                failure.append(exc)

        self._database_call = threading.Thread(target=run, name="service-monitor-database", daemon=True)
        self._database_call.start()
        self._database_call.join(self._database_timeout)
        if failure:
            raise failure[0]
        if not result:
            raise _DatabaseHangsError
        return result[0]

    def _prepare(self) -> bool:
        if not self._is_chosen():
            return False
        self._load_channels()
        if not self._loaded:
            self._resume()
        return True

    def _is_chosen(self) -> bool:
        """Hold the lock on a connection of its own. Raises SQLAlchemyError while the database is away."""
        if self._lock is not None:
            try:
                self._lock.execute(text("SELECT 1"))
                self._lock.commit()
                return True
            except SQLAlchemyError:
                self.close()
        try:
            connection = self._engine.connect()
        except SQLAlchemyError:
            # The process that watched through the outage goes first when the database is back.
            self._stand_back = STAND_BACK_CHECKS
            raise
        try:
            if self._stand_back and not self._loaded:
                self._stand_back -= 1
                chosen = False
            else:
                # The lock of a host that died is free again after a minute, not after hours.
                for setting, value in (("idle", 30), ("interval", 10), ("count", 3)):
                    connection.execute(text(f"SET tcp_keepalives_{setting} = {value}"))
                chosen = bool(connection.scalar(text("SELECT pg_try_advisory_lock(:key)"), {"key": LOCK_KEY}))
                connection.commit()
        except SQLAlchemyError:
            connection.close()
            raise
        if chosen:
            self._lock = connection
        else:
            connection.close()
        return chosen

    def _load_channels(self) -> None:
        with Session(self._engine) as session:
            rows = session.scalars(select(ServiceAlertChannel)).all()
        channels = []
        for row in rows:
            try:
                target = json.loads(unseal(self._settings, row.target_sealed, context=channel_context(row.id)))
            except SecretBoxError:
                logger.error("Service alert channel %s cannot be decrypted; add it again", row.id)
                continue
            channels.append((row.id, row.kind, target))
        self._channels = channels

    def _resume(self) -> None:
        """Pick up what an earlier process left: open incidents, unsent messages, and the time nobody ran."""
        with Session(self._engine) as session:
            state = session.get(ServiceMonitorState, 1)
            for row in session.scalars(select(ServiceIncident).where(ServiceIncident.ended_at.is_(None))):
                self._service(row.service_key).incident = _Incident(row.id, row.started_at)
            waiting = state.waiting if state is not None else []
        self._pending.messages = [
            _Waiting(
                uuid.UUID(item["channel_id"]),
                ServiceMessage(item["subject"], item["text"], item["data"]),
                item["attempts"],
            )
            for item in waiting
        ]
        self._loaded = True
        # Until this process started, not until now: it may have run all along, waiting for the lock.
        now = self._running_since
        if state is None or now - state.last_check_at <= max(MAIN_SERVER_GAP, 3 * self._interval):
            return
        started = state.last_check_at
        incident = _Incident(uuid.uuid4(), started, now)
        self._pending.incidents[incident.id] = (MAIN_SERVER, incident)
        minute = max(started + self._interval, now - KEEP)
        while minute < now:
            self._count(MAIN_SERVER, minute, working=False)
            minute += self._interval
        self._announce(
            f"{_name(MAIN_SERVER)} was not running",
            [
                f"It was not running from {_clock(started)} to {_clock(now)} ({_length(now - started)}).",
                f"During that time: {_BY_KEY[MAIN_SERVER].impact}",
                "It works again.",
            ],
            {"event": "service.recovered", "services": [_entry(MAIN_SERVER, started, now)]},
        )

    def _service(self, key: str) -> _Service:
        return self._services.setdefault(key, _Service())

    def _count(self, key: str, at: datetime, *, working: bool) -> None:
        counts = self._pending.hours.setdefault((key, at.replace(minute=0, second=0, microsecond=0)), [0, 0])
        counts[0] += working
        counts[1] += 1

    def _observe(self, results: list[ServiceHealth]) -> None:
        now = self._now()
        self._checked_at = now
        failed: list[tuple[str, _Incident]] = []
        recovered: list[tuple[str, _Incident]] = []
        for result in results:
            service = self._service(result.key)
            if result.status == "off":
                if service.incident is not None:  # switched off on purpose, so no all-clear
                    self._end(result.key, service, now)
                self._services[result.key] = _Service()
                continue
            working = result.status == "working"
            self._count(result.key, now, working=working)
            if working:
                service.since = service.since if service.worked else now
                service.worked, service.failed = service.worked + 1, 0
                if service.incident is not None and service.worked >= WORKING_CHECKS_BEFORE_ALL_CLEAR:
                    recovered.append((result.key, self._end(result.key, service, service.since)))
            else:
                service.since = service.since if service.failed else now
                service.failed, service.worked = service.failed + 1, 0
                if service.incident is None and service.failed >= FAILED_CHECKS_BEFORE_ALERT:
                    service.incident = _Incident(uuid.uuid4(), service.since)
                    self._pending.incidents[service.incident.id] = (result.key, service.incident)
                    failed.append((result.key, service.incident))
        shown = {result.key for result in results}
        for key, service in self._services.items():
            if key not in shown and service.incident is not None:  # no longer part of the installation
                self._end(key, service, now)
        if failed:
            lines = []
            for key, incident in failed:
                lines.append(f"{_name(key)} has not been working since {_clock(incident.started_at)}.")
                lines.append(f"What does not work now: {_BY_KEY[key].impact}")
            self._announce(
                _subject(failed, "does not work", "do not work"),
                lines,
                {"event": "service.failed", "services": [_entry(k, i.started_at, None) for k, i in failed]},
            )
        if recovered:
            self._announce(
                _subject(recovered, "works again", "work again"),
                [
                    f"{_name(key)} works again. It did not work for {_length(i.ended_at - i.started_at)}."
                    for key, i in recovered
                ],
                {
                    "event": "service.recovered",
                    "services": [_entry(k, i.started_at, i.ended_at) for k, i in recovered],
                },
            )

    def _end(self, key: str, service: _Service, at: datetime) -> _Incident:
        incident = service.incident
        incident.ended_at = max(at, incident.started_at)
        self._pending.incidents[incident.id] = (key, incident)
        service.incident = None
        return incident

    def _announce(self, subject: str, lines: list[str], data: dict[str, Any]) -> None:
        message = service_message(self._settings, subject, lines, data)
        logger.warning("Service alert: %s", message.subject)
        self._pending.messages += [_Waiting(channel_id, message) for channel_id, _, _ in self._channels]

    def _start_sending(self) -> None:
        """Deliver in a thread of its own: receivers that do not answer must not hold up the checks."""
        if self._sender is not None and self._sender.is_alive():
            return
        self._sender = threading.Thread(target=self._send, name="service-monitor-alerts", daemon=True)
        self._sender.start()
        # Usually done by then, so what is saved next no longer lists them.
        self._sender.join(SENDING_HEAD_START_SECONDS)

    def _send(self) -> None:
        pending = self._pending
        targets = {channel_id: (kind, target) for channel_id, kind, target in self._channels}
        with self._guard:
            waiting = list(pending.messages)
        unreachable: set[uuid.UUID] = set()
        for item in waiting:
            done = item.channel_id not in targets  # removed meanwhile
            if not done and item.channel_id not in unreachable:
                kind, target = targets[item.channel_id]
                try:
                    remark = self._delivery.send(kind, target, item.message)
                    if remark:
                        logger.warning("Service alert to %s channel %s: %s", kind, item.channel_id, remark)
                    done = True
                except Exception as exc:
                    unreachable.add(item.channel_id)  # keep the order: later messages wait too
                    reason = exc if isinstance(exc, DeliveryError) else type(exc).__name__
                    logger.warning("Service alert to %s channel %s failed: %s", kind, item.channel_id, reason)
            with self._guard:
                item.attempts -= 1
                if done or item.attempts <= 0:
                    pending.messages.remove(item)

    def _save(self, *, leaving: bool = False) -> bool:
        """Write what is pending. ``leaving``: another process is the chosen one and keeps the state row."""
        pending, now = self._pending, self._checked_at
        with self._guard:
            hours = {key: tuple(counts) for key, counts in pending.hours.items()}
            incidents = [
                (service_key, incident.id, incident.started_at, incident.ended_at)
                for service_key, incident in pending.incidents.values()
            ]
            waiting = [
                {
                    "channel_id": str(item.channel_id),
                    "subject": item.message.subject,
                    "text": item.message.text,
                    "data": item.message.data,
                    "attempts": item.attempts,
                }
                for item in pending.messages
            ]
        clean = self._cleaned is None or now - self._cleaned >= timedelta(hours=1)
        with Session(self._engine) as session:
            for (key, hour), (working, total) in hours.items():
                statement = insert(ServiceUptimeHour).values(service_key=key, hour=hour, working=working, total=total)
                session.execute(
                    statement.on_conflict_do_update(
                        index_elements=["service_key", "hour"],
                        set_={
                            "working": ServiceUptimeHour.working + statement.excluded.working,
                            "total": ServiceUptimeHour.total + statement.excluded.total,
                        },
                    )
                )
            for key, incident_id, started_at, ended_at in incidents:
                session.merge(
                    ServiceIncident(id=incident_id, service_key=key, started_at=started_at, ended_at=ended_at)
                )
            if not leaving:
                session.merge(ServiceMonitorState(id=1, last_check_at=now, waiting=waiting))
            if clean:
                session.execute(delete(ServiceUptimeHour).where(ServiceUptimeHour.hour < now - KEEP))
                session.execute(delete(ServiceIncident).where(ServiceIncident.ended_at < now - KEEP))
            session.commit()
        if clean:
            self._cleaned = now
        with self._guard:
            # Only what was written: checks may have gone on while the database was slow.
            for key, (working, total) in hours.items():
                counts = pending.hours[key]
                counts[0] -= working
                counts[1] -= total
                if not counts[1]:
                    del pending.hours[key]
            for _, incident_id, _, ended_at in incidents:
                if pending.incidents[incident_id][1].ended_at == ended_at:
                    del pending.incidents[incident_id]
        return True


def service_message(settings: Settings, subject: str, lines: list[str], data: dict[str, Any]) -> ServiceMessage:
    link = (settings.rules_console_url or settings.data_plane_public_url).rstrip("/")
    site = link.split("://", 1)[-1]
    prefix = f"MeteorCloud ({site})" if site else "MeteorCloud"
    if link:
        lines = [*lines, f"{link}/system-health"]
    return ServiceMessage(
        subject=f"{prefix}: {subject}", text="\n".join([f"{prefix}: {subject}", "", *lines]), data=data
    )


def _name(key: str) -> str:
    return _BY_KEY[key].name


def _subject(items: list[tuple[str, _Incident]], one: str, many: str) -> str:
    if len(items) == 1:
        return f"{_name(items[0][0])} {one}"
    return f"{len(items)} services {many}"


def _entry(key: str, started_at: datetime, ended_at: datetime | None) -> dict[str, Any]:
    return {
        "key": key,
        "name": _name(key),
        "started_at": started_at.isoformat(),
        "ended_at": ended_at.isoformat() if ended_at else None,
    }


def _clock(at: datetime) -> str:
    return at.astimezone(UTC).strftime("%d %b %H:%M UTC")


def _length(value: timedelta) -> str:
    minutes = max(1, round(value.total_seconds() / 60))
    if minutes < 60:
        return f"{minutes} minute{'s' if minutes != 1 else ''}"
    hours, minutes = divmod(minutes, 60)
    if hours < 48:
        return f"{hours} h {minutes} min"
    return f"{hours // 24} days {hours % 24} h"


def _forget_last_check(engine: Engine) -> None:
    with Session(engine) as session:
        session.execute(delete(ServiceMonitorState))
        session.commit()


async def run_service_monitor(interval_seconds: float) -> None:
    from app.adapters.alert_delivery import DirectAlertDelivery
    from app.core.config import get_settings
    from app.system_health.router import get_system_health_checker

    settings = get_settings()
    # Its own connection, that gives up quickly: a database that hangs must not stop the checks.
    engine = create_engine(
        settings.database_url,
        poolclass=NullPool,
        connect_args={"connect_timeout": 5, "keepalives_idle": 10, "tcp_user_timeout": 10_000},
    )
    if interval_seconds <= 0:
        # Forget the last check, or the time without checks would count as an outage once it is on again.
        try:
            await asyncio.to_thread(_forget_last_check, engine)
        except SQLAlchemyError as exc:
            logger.warning("Service monitor state could not be cleared: %s", type(exc).__name__)
        return
    monitor = ServiceMonitor(
        engine,
        settings=settings,
        check=get_system_health_checker().check,
        delivery=DirectAlertDelivery(settings),
        interval=timedelta(seconds=interval_seconds),
    )
    try:
        while True:
            try:
                await asyncio.to_thread(monitor.tick)
            except Exception:
                logger.exception("Service monitor failed")
            await asyncio.sleep(interval_seconds)
    finally:
        monitor.close()
