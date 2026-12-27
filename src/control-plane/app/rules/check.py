"""What a rule would do right now: its conditions compared with what devices last reported.

For the rule form, so a person can choose a limit from real values. The engine stays the
authority: this ignores how long a condition must last, and nothing is stored.
"""

from __future__ import annotations

import math
import operator
import sys
import uuid
from collections.abc import Callable, Iterable
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from itertools import batched
from typing import Any

from pydantic import ValidationError

from app.core.exceptions import AppError, ValidationAppError
from app.dashboards.metrics import adds_up, describe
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
# The same for devices watched as one, as the engine counts them (docs: scope.combine).
CURRENT_COMBINED = timedelta(minutes=15)
# Only one sample a day of these is stored, so a window over them can't be answered.
_THINNED = "disk_"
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


def _over_window(function: str, w: dict[str, Any]) -> float | None:
    if function == "count":
        return float(w["count"])
    if function == "sum":
        return w["avg"] * w["count"]
    if function in ("delta", "rate"):
        # As in the engine: a single reading has not changed yet.
        if w["count"] < 2:
            return None
        change = w["last"] - w["first"]
        seconds = (_time(w["last_at"]) - _time(w["first_at"])).total_seconds()
        return change if function == "delta" else (change / seconds if seconds else None)
    return w[function]


def _together(values: list[float], *, average: bool) -> float:
    """As the engine puts devices together: never infinite."""
    total = sum(values)
    if average:
        total /= len(values)
        if math.isinf(total):  # only the total is too large
            total = sum(v / len(values) for v in values)
    return max(-sys.float_info.max, min(sys.float_info.max, total))


def _merged(a: dict[str, Any], b: dict[str, Any]) -> dict[str, Any]:
    """The windows of two streams of one device as the engine sees them: as one."""
    count = a["count"] + b["count"]
    early = min(a, b, key=lambda w: _time(w["first_at"]))
    late = max(a, b, key=lambda w: _time(w["last_at"]))
    return {
        "first": early["first"],
        "first_at": early["first_at"],
        "last": late["last"],
        "last_at": late["last_at"],
        "avg": (a["avg"] * a["count"] + b["avg"] * b["count"]) / count,
        "min": min(a["min"], b["min"]),
        "max": max(a["max"], b["max"]),
        "count": count,
    }


def _complete(c: CheckCondition) -> bool:
    if c.value is None:
        return False
    return c.operator != "between" or (c.max is not None and c.max >= c.value)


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
        rows = list(
            self.rules.session.scalars(
                self.rules._enabled_devices(membership, organization_id, Device).order_by(Device.name, Device.id)
            )
        )
        devices = {str(d.id): d for d in rows if scope_matches(request.scope, organization_id, d)}
        names = {id_: d.name for id_, d in devices.items()}
        combine = request.scope.get("combine")
        current = CURRENT_COMBINED if combine else CURRENT
        fresh = datetime.now(UTC) - current
        readings = {
            id_: d.mqtt_metrics or {} for id_, d in devices.items() if d.mqtt_metrics_at and d.mqtt_metrics_at >= fresh
        }
        result = RuleCheck(devices_total=len(names), devices_reporting=0, conditions=[], alerting=None, devices=[])
        application_id = request.scope.get("application_id")
        see_apps = self.rules.authz.has_permission(membership, "application.read")
        refs = [self._refs(c, request.streams, application_id if see_apps else None) for c in request.conditions]
        self.rules.session.commit()  # no database connection held while the data plane answers

        ids = list(names)
        found: list[Values | None] = []
        for c, metrics in zip(request.conditions, refs, strict=True):
            if c.kind == "value" and metrics and metrics[0].source == "device":
                # What the device said last. The history keeps fewer samples of some readings.
                said = {
                    id_: float(v)
                    for id_, r in readings.items()
                    if isinstance(v := r.get(c.field), int | float) and not isinstance(v, bool)
                }
                # A device may send its readings in several messages, and only the last one is kept here.
                rest = [id_ for id_, r in readings.items() if r.get(c.field) is None]
                if rest and self.data_plane is not None:
                    with suppress(AppError):  # without a history, what was said last has to do
                        said |= self._values(organization_id, rest, c, metrics[:1], current)
                found.append(said)
                continue
            thinned = bool(metrics) and metrics[0].source == "device" and c.field.startswith(_THINNED)
            # The lowest total in a window is not the total of the devices' lowest values.
            unknown = combine and c.kind == "aggregate" and c.function in ("min", "max")
            if not metrics or not ids or thinned or unknown or self.data_plane is None:
                found.append(None)
                continue
            try:
                values = self._values(organization_id, ids, c, metrics, current)
                if combine and c.kind == "aggregate":
                    # A device that is silent in a short window still counts with its last value.
                    last = c.model_copy(update={"kind": "value"})
                    values = self._values(organization_id, ids, last, metrics, current) | values
                found.append(values)
            except AppError:
                found.append(None)  # the form still works without current values
        for c, metrics, values in zip(request.conditions, refs, found, strict=True):
            result.conditions.append(self._describe(organization_id, names, c, metrics, values))
        if combine:
            for shown, values in zip(result.conditions, found, strict=True):
                if values:
                    shown.combined = _together(list(values.values()), average=combine == "average")
        result.devices_reporting = len({d for values in found if values for d in values})
        # An app's stored values say nothing about an engine that does not get its events.
        heard = self.rules.settings.rules_app_events or all(m.source == "device" for some in refs for m in some)
        if (
            found
            and heard
            and all(v is not None and _complete(c) for c, v in zip(request.conditions, found, strict=True))
        ):
            if combine:
                together = [shown.combined for shown in result.conditions]
                over = {
                    None if v is None else _is_over(c, v) for c, v in zip(request.conditions, together, strict=True)
                }
                decides = request.match != "all"  # one condition that is this settles it
                if decides in over:
                    result.alerting = int(decides)
                elif None not in over:  # else no device has a value: the engine keeps what it last found
                    result.alerting = int(not decides)
            else:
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
        for some in batched(ids, MAX_DEVICES, strict=False):
            for part in batched(metrics, MAX_METRICS, strict=False):
                wire = [{**m.model_dump(mode="json"), "application_id": str(m.application_id or "")} for m in part]
                body = {"device_ids": list(some), "metrics": wire, "since": since.isoformat().replace("+00:00", "Z")}
                yield from ask(organization_id=organization_id, body=body).get("values", [])

    def _windows(
        self, organization_id: uuid.UUID, ids: list[str], metrics: list[MetricRef], since: datetime
    ) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for w in self._ask(organization_id, ids, metrics, since, window=True):
            device = w["device_id"]
            out[device] = _merged(out[device], w) if device in out else w
        return out

    def _values(
        self,
        organization_id: uuid.UUID,
        ids: list[str],
        c: CheckCondition,
        metrics: list[MetricRef],
        current: timedelta,
    ) -> Values:
        now = datetime.now(UTC).replace(microsecond=0)
        if c.kind == "aggregate":
            windows = self._windows(
                organization_id, ids, metrics, now - timedelta(seconds=parse_duration(c.window) or 0)
            )
            out = {d: v for d, w in windows.items() if (v := _over_window(c.function, w)) is not None}
            if c.function == "count":
                # Silent now, but it did report: the engine counts 0 there.
                day = self._windows(organization_id, ids, metrics, now - timedelta(days=1))
                out |= {d: 0.0 for d in day if d not in out}
            return out
        newest: dict[str, tuple[datetime, float]] = {}
        for v in self._ask(organization_id, ids, metrics, now - current, window=False):
            at = _time(v["at"])
            if v["device_id"] not in newest or at > newest[v["device_id"]][0]:
                newest[v["device_id"]] = (at, v["value"])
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
        summable = adds_up(unit)
        if c.kind == "aggregate" and c.function == "count":
            unit = ""
        if c.kind == "aggregate" and c.function == "rate":
            unit = f"{unit}/s" if unit else ""
        out = CheckedCondition(label=label, unit=unit, adds_up=summable, checked=values is not None)
        if not values:
            return out
        out.devices = len(values)
        ends = sorted(values, key=lambda d: (values[d], names[d].lower()))
        out.lowest, out.highest = (
            CheckedDevice(device_id=uuid.UUID(d), device_name=names[d], value=values[d]) for d in (ends[0], ends[-1])
        )
        level = c.kind == "value" or c.function in ("avg", "min", "max")
        if level and self.data_plane is not None and c.operator in ("gt", "gte"):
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
                for w in self._windows(organization_id, ids, metrics, now - timedelta(days=1)).values()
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
