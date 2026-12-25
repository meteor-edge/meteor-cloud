"""What a rule would do right now: its conditions compared with what devices last reported.

For the rule form, so a person can choose a limit from real values. The engine stays the
authority: this ignores how long a condition must last, and nothing is stored.
"""

from __future__ import annotations

import operator
import uuid
from collections.abc import Callable, Iterable
from datetime import UTC, datetime, timedelta
from typing import Any

from pydantic import ValidationError

from app.core.exceptions import AppError, ValidationAppError
from app.dashboards.metrics import describe
from app.dashboards.schemas import MetricRef
from app.devices.models import Device
from app.identity.models import User
from app.ports.data_plane import DataPlaneApi
from app.rules.definition import DEFAULT_STREAM, RuleDefinitionError, parse_duration, scope_problems
from app.rules.schemas import CheckCondition, CheckedCondition, CheckedDevice, RuleCheck, RuleCheckRequest
from app.rules.service import RuleService, scope_matches

MAX_DEVICES = 5000  # as the data plane bounds it
MAX_METRICS = 8  # per data plane request
SHOWN = 5
# A reading older than this is not "now".
CURRENT = timedelta(hours=1)
DISK_SAMPLE_AGE = timedelta(hours=25)  # one disk sample is stored per day
# How many devices are looked at, over a day, to tell a running total.
TOTAL_SAMPLE = 20
TOTAL_SPAN = timedelta(hours=12)
_TOTAL_NAMES = ("kwh", "wh", "total", "count", "counter")

_COMPARE: dict[str, Callable[[float, float], bool]] = {
    "gt": operator.gt,
    "gte": operator.ge,
    "lt": operator.lt,
    "lte": operator.le,
    "eq": operator.eq,
    "ne": operator.ne,
}

# The value of one condition per device id.
Values = dict[str, float]


def _over_window(function: str, w: dict[str, Any]) -> float:
    if function == "count":
        return float(w["count"])
    if function == "sum":
        return w["avg"] * w["count"]
    if function in ("delta", "rate"):
        change = w["last"] - w["first"]
        seconds = (_time(w["last_at"]) - _time(w["first_at"])).total_seconds()
        return change if function == "delta" else (change / seconds if seconds else 0.0)
    return w[function]


def _time(text: str) -> datetime:
    return datetime.fromisoformat(text)


def _is_over(c: CheckCondition, value: float) -> bool:
    assert c.value is not None
    if c.operator == "between":
        return c.max is not None and c.value <= value <= c.max
    return _COMPARE[c.operator](value, c.value)


class RuleChecker:
    def __init__(self, rules: RuleService, data_plane: DataPlaneApi | None) -> None:
        self.rules = rules
        self.data_plane = data_plane

    def check(self, *, actor: User, organization_id: uuid.UUID, request: RuleCheckRequest) -> RuleCheck:
        membership = self.rules._authorize(actor, organization_id, "rule.read")
        self.rules.authz.require_role_permission(membership, "device.read")
        problems = scope_problems(request.scope)
        if problems:
            raise ValidationAppError("invalid_scope", str(RuleDefinitionError(problems)))
        rows = self.rules.session.scalars(
            self.rules._enabled_devices(membership, organization_id, Device).order_by(Device.name, Device.id)
        )
        names = {str(d.id): d.name for d in rows if scope_matches(request.scope, organization_id, d)}
        result = RuleCheck(devices_total=len(names), devices_reporting=0, conditions=[], alerting=None, devices=[])
        application_id = request.scope.get("application_id")
        see_apps = self.rules.authz.has_permission(membership, "application.read")
        refs = [self._refs(c, request.streams, application_id if see_apps else None) for c in request.conditions]
        self.rules.session.commit()  # no database connection held while the data plane answers

        ids = list(names)[:MAX_DEVICES]
        found: list[Values | None] = []
        for c, metrics in zip(request.conditions, refs, strict=True):
            if not metrics or not ids or self.data_plane is None:
                found.append(None)
                continue
            try:
                found.append(self._values(organization_id, ids, c, metrics))
            except AppError:
                found.append(None)  # the form still works without current values
        for c, metrics, values in zip(request.conditions, refs, found, strict=True):
            result.conditions.append(self._describe(organization_id, names, c, metrics, values))
        result.devices_reporting = len({d for values in found if values for d in values})
        if found and all(v is not None and c.value is not None for c, v in zip(request.conditions, found, strict=True)):
            self._alerting(result, names, request, [v or {} for v in found])
        return result

    @staticmethod
    def _refs(c: CheckCondition, streams: list[str], application_id: Any) -> list[MetricRef]:
        """The metric in every stream the rule reads; none where stored values can't answer."""
        if c.kind == "absence" or not c.field:
            return []
        refs = []
        for stream in streams or [DEFAULT_STREAM]:
            source: dict[str, Any] = {"source": "device"}
            if stream != DEFAULT_STREAM:
                source = {"source": "app", "application_id": application_id, "stream": stream}
            try:
                refs.append(MetricRef(**source, name=c.field))
            except ValidationError:
                return []  # any app by stream name, another device stream, or a field that is not stored
        return refs

    def _ask(
        self, organization_id: uuid.UUID, ids: list[str], metrics: list[MetricRef], since: datetime, *, window: bool
    ) -> Iterable[dict[str, Any]]:
        assert self.data_plane is not None
        ask = self.data_plane.metrics_window if window else self.data_plane.metrics_latest
        for at in range(0, len(metrics), MAX_METRICS):
            wire = [
                {**m.model_dump(mode="json"), "application_id": str(m.application_id or "")}
                for m in metrics[at : at + MAX_METRICS]
            ]
            body = {"device_ids": ids, "metrics": wire, "since": since.isoformat().replace("+00:00", "Z")}
            yield from ask(organization_id=organization_id, body=body).get("values", [])

    def _values(
        self, organization_id: uuid.UUID, ids: list[str], c: CheckCondition, metrics: list[MetricRef]
    ) -> Values:
        now = datetime.now(UTC).replace(microsecond=0)
        window = c.kind == "aggregate"
        if window:
            since = now - timedelta(seconds=parse_duration(c.window) or 0)
        else:
            since = now - (DISK_SAMPLE_AGE if c.field.startswith("disk_") else CURRENT)
        newest: dict[str, tuple[datetime, float]] = {}
        for v in self._ask(organization_id, ids, metrics, since, window=window):
            at = _time(v["last_at" if window else "at"])
            value = _over_window(c.function, v) if window else v["value"]
            if v["device_id"] not in newest or at > newest[v["device_id"]][0]:
                newest[v["device_id"]] = (at, value)
        return {device: value for device, (_, value) in newest.items()}

    def _describe(
        self,
        organization_id: uuid.UUID,
        names: dict[str, str],
        c: CheckCondition,
        metrics: list[MetricRef],
        values: Values | None,
    ) -> CheckedCondition:
        if c.kind == "absence" or not c.field:
            return CheckedCondition(label="", unit="")
        label, unit = describe("app" if metrics and metrics[0].source == "app" else "device", c.field)
        if c.kind == "aggregate" and c.function == "count":
            unit = ""
        if c.kind == "aggregate" and c.function == "rate":
            unit = f"{unit}/s" if unit else ""
        out = CheckedCondition(label=label, unit=unit, checked=values is not None)
        if not values:
            return out
        ends = sorted(values, key=lambda d: (values[d], names[d].lower()))
        out.lowest, out.highest = (
            CheckedDevice(device_id=uuid.UUID(d), device_name=names[d], value=values[d]) for d in (ends[0], ends[-1])
        )
        level = c.kind == "value" or c.function in ("avg", "min", "max")
        if level and c.operator in ("gt", "gte"):
            out.running_total = self._only_rises(organization_id, list(values)[:TOTAL_SAMPLE], c, metrics)
        return out

    def _only_rises(
        self, organization_id: uuid.UUID, ids: list[str], c: CheckCondition, metrics: list[MetricRef]
    ) -> bool:
        """A meter that only counts up passes any limit once and stays above it."""
        now = datetime.now(UTC).replace(microsecond=0)
        try:
            seen = [
                w
                for w in self._ask(organization_id, ids, metrics, now - timedelta(days=1), window=True)
                if w["count"] >= 3
            ]
        except AppError:
            return False
        if not seen or any(w["first"] != w["min"] or w["last"] != w["max"] for w in seen):
            return False
        if all(w["last"] == w["first"] for w in seen):
            return False
        named = c.field.lower().replace(".", "_").rsplit("_", 1)[-1] in _TOTAL_NAMES
        return named or max(_time(w["last_at"]) - _time(w["first_at"]) for w in seen) >= TOTAL_SPAN

    @staticmethod
    def _alerting(result: RuleCheck, names: dict[str, str], request: RuleCheckRequest, found: list[Values]) -> None:
        together = all if request.match == "all" else any
        over = [
            d
            for d in names
            if together(
                d in values and _is_over(c, values[d]) for c, values in zip(request.conditions, found, strict=True)
            )
        ]
        first = request.conditions[0]
        # The worst first: far above an upper limit, far below a lower one.
        sign = 1 if first.operator in ("lt", "lte") else -1
        over.sort(key=lambda d: (sign * found[0].get(d, float("inf")), names[d].lower()))
        result.alerting = len(over)
        result.devices = [
            CheckedDevice(device_id=uuid.UUID(d), device_name=names[d], value=found[0].get(d)) for d in over[:SHOWN]
        ]
