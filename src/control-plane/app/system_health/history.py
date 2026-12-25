"""Reads what the monitor recorded, and manages who is told."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.audit.service import AuditRecorder
from app.core.config import Settings
from app.core.exceptions import ConflictError, NotFoundError
from app.core.secretbox import SecretBoxError, seal, unseal
from app.identity.models import User
from app.ports.alert_delivery import AlertDelivery, DeliveryError
from app.system_health.catalog import SERVICES
from app.system_health.models import ServiceAlertChannel, ServiceIncident, ServiceUptimeHour
from app.system_health.monitor import channel_context, service_message
from app.system_health.schemas import (
    AlertChannelCreate,
    AlertChannelTestResult,
    IncidentResponse,
    ServiceUptime,
    UptimeDay,
    UptimeResponse,
)

MAX_CHANNELS = 20
MAX_INCIDENTS = 50


class ServiceHistory:
    def __init__(self, session: Session, settings: Settings) -> None:
        self.session = session
        self.settings = settings

    def uptime(self, days: int) -> UptimeResponse:
        today = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
        first = today - timedelta(days=days - 1)
        day = func.date_trunc("day", ServiceUptimeHour.hour, "UTC")
        counts = {
            (key, at.astimezone(UTC).date()): (working, total)
            for key, at, working, total in self.session.execute(
                select(
                    ServiceUptimeHour.service_key,
                    day,
                    func.sum(ServiceUptimeHour.working),
                    func.sum(ServiceUptimeHour.total),
                )
                .where(ServiceUptimeHour.hour >= first)
                .group_by(ServiceUptimeHour.service_key, day)
            )
        }
        dates = [(first + timedelta(days=n)).date() for n in range(days)]
        services = []
        for service in SERVICES:
            found = [counts.get((service.key, date), (0, 0)) for date in dates]
            services.append(
                ServiceUptime(
                    key=service.key,
                    percent=_percent(sum(w for w, _ in found), sum(t for _, t in found)),
                    days=[UptimeDay(day=date, percent=_percent(*found[n])) for n, date in enumerate(dates)],
                )
            )
        names = {service.key: service.name for service in SERVICES}
        incidents = self.session.scalars(
            select(ServiceIncident)
            .where(or_(ServiceIncident.ended_at.is_(None), ServiceIncident.ended_at >= first))
            .where(ServiceIncident.service_key.in_(names))
            .order_by(ServiceIncident.started_at.desc())
            .limit(MAX_INCIDENTS)
        )
        return UptimeResponse(
            monitoring=self.settings.service_monitor_interval_seconds > 0,
            services=services,
            incidents=[
                IncidentResponse(
                    id=row.id,
                    service_key=row.service_key,
                    name=names[row.service_key],
                    started_at=row.started_at,
                    ended_at=row.ended_at,
                )
                for row in incidents
            ],
        )

    def channels(self) -> list[ServiceAlertChannel]:
        return list(self.session.scalars(select(ServiceAlertChannel).order_by(ServiceAlertChannel.created_at)))

    def add_channel(self, actor: User, payload: AlertChannelCreate) -> ServiceAlertChannel:
        if len(self.channels()) >= MAX_CHANNELS:
            raise ConflictError("too_many_alert_channels", f"There can be at most {MAX_CHANNELS} alert channels.")
        target: dict[str, Any]
        if payload.url is not None:
            target, label = {"url": str(payload.url)}, payload.url.host or ""
        elif payload.kind == "email":
            target = {"recipients": payload.recipients}
            label = ", ".join(payload.recipients or [])
        else:
            target, label = {"chat_id": payload.chat_id, "secret": payload.secret}, f"Chat {payload.chat_id}"
        channel_id = uuid.uuid4()
        row = ServiceAlertChannel(
            id=channel_id,
            kind=payload.kind,
            label=label[:2048],
            target_sealed=seal(self.settings, json.dumps(target), context=channel_context(channel_id)),
        )
        self.session.add(row)
        self._audit(actor, "service_alert_channel.created", row)
        self.session.commit()
        self.session.refresh(row)
        return row

    def remove_channel(self, actor: User, channel_id: uuid.UUID) -> None:
        row = self._channel(channel_id)
        self._audit(actor, "service_alert_channel.deleted", row)
        self.session.delete(row)
        self.session.commit()

    def test_channel(self, channel_id: uuid.UUID, delivery: AlertDelivery) -> AlertChannelTestResult:
        row = self._channel(channel_id)
        try:
            target = json.loads(unseal(self.settings, row.target_sealed, context=channel_context(row.id)))
        except SecretBoxError:
            error = "The saved channel cannot be read anymore. Remove it and add it again."
            return AlertChannelTestResult(delivered=False, error=error)
        message = service_message(
            self.settings,
            "Test message",
            ["If a service of your installation stops working, you will be told here."],
            {"event": "service.test", "services": []},
        )
        self.session.rollback()  # do not hold a connection while waiting for the receiver
        try:
            remark = delivery.send(row.kind, target, message)
        except DeliveryError as exc:
            return AlertChannelTestResult(delivered=False, error=str(exc))
        return AlertChannelTestResult(delivered=True, error=remark)

    def _channel(self, channel_id: uuid.UUID) -> ServiceAlertChannel:
        row = self.session.get(ServiceAlertChannel, channel_id)
        if row is None:
            raise NotFoundError("alert_channel_not_found", "Alert channel not found.")
        return row

    def _audit(self, actor: User, action: str, row: ServiceAlertChannel) -> None:
        AuditRecorder(self.session).record(
            actor=actor,
            action=action,
            resource_type="service_alert_channel",
            resource_id=row.id,
            metadata={"kind": row.kind, "label": row.label},
        )


def _percent(working: int, total: int) -> float | None:
    """Two decimals, and never 100 when a check failed."""
    if not total:
        return None
    return 100.0 if working == total else min(99.99, round(100 * working / total, 2))
