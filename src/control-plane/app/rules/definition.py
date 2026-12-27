"""Validation of rule definitions (contracts/rules-v1.md).

This mirrors the data plane's Go validator (``internal/rules/dsl``), which stays the
authority: the engine re-validates every rule it loads and refuses one it cannot
compile. Both, and the JSON schema, are tested against ``contracts/rules-v1.examples.json``
and ``contracts/rules-v1.invalid.json``. Validation here
gives the API immediate, path-addressed errors without a round trip to the data plane.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import uuid
from dataclasses import dataclass
from typing import Any

SCHEMA_VERSION = 1
SEVERITIES = ("info", "warning", "critical")
SCOPES = ("device", "group", "device_type", "organization", "platform")
NODE_TYPES = ("comparison", "all", "any", "not", "duration", "count_within", "consecutive", "aggregate", "absence")
OPERATORS = ("eq", "ne", "gt", "gte", "lt", "lte", "between", "in", "not_in", "exists", "not_exists")
FUNCTIONS = ("avg", "min", "max", "sum", "count", "delta", "rate")
ACTION_TYPES = ("alert", "webhook", "command", "notification", "platform_event")
DEFAULT_STREAM = "meteor.device.metrics"
COMBINES = ("average", "total")  # several devices watched as one (scope.combine)
MIN_COMBINED_WINDOW = 60.0

# Streams the rule engine receives (device-ingest puts them on JetStream). App
# streams do not reach it yet (issue #139), so a rule on them never fires.
ENGINE_STREAMS = frozenset(
    {"meteor.device.metrics", "meteor.device.status", "meteor.device.events", "meteor.device.logs"}
)
UNRECEIVED_STREAM = (
    "The rule engine does not receive this stream yet, so the rule will never match its events. "
    "Today it receives the device's own metrics, status, events and logs (meteor.device.*)."
)
UNRECEIVED_ABSENCE = (
    "The rule engine does not receive this stream yet, so an absence on it fires on every device in scope "
    "once the duration passes. Today it receives the device's own metrics, status, events and logs (meteor.device.*)."
)
# Application (SDK) streams reach the engine only when the data API publishes app events
# (DATAPLANE_APP_EVENTS_NATS=true; the control plane reads the same switch as RULES_APP_EVENTS).
APP_EVENTS_OFF = (
    "Application streams reach the rule engine only when app events are turned on (DATAPLANE_APP_EVENTS_NATS=true)"
)
UNRECEIVED_APP_STREAM = f"{APP_EVENTS_OFF}, so until then the rule never matches this stream's events."
UNRECEIVED_APP_ABSENCE = (
    f"{APP_EVENTS_OFF}, so until then an absence on this stream fires on every device in scope "
    "once the duration passes."
)
APP_ABSENCE_EVERY_DEVICE = (
    "Without an application in the scope, an absence on an application stream watches every device "
    "in scope, so it fires on devices that never run the application once the duration passes. "
    "Set scope.application_id to watch only devices that send that application's events."
)

MAX_DEPTH = 8
MAX_NODES = 64
MIN_WINDOW = 1.0
MAX_WINDOW = 24 * 3600.0
MAX_ACTIONS = 10
MAX_LIST_ITEMS = 100
MAX_DEVICES = 1000
MAX_PARAMS = 4096

TOP_KEYS = {
    "schema_version",
    "name",
    "description",
    "enabled",
    "severity",
    "scope",
    "source",
    "condition",
    "resolve",
    "cooldown",
    "alerting",
    "actions",
    "late_tolerance",
}
NODE_KEYS = {
    "type",
    "field",
    "operator",
    "value",
    "values",
    "min",
    "max",
    "conditions",
    "condition",
    "duration",
    "window",
    "min_count",
    "count",
    "function",
    "streams",
}
# Keys each node type may carry besides "type".
ALLOWED = {
    "comparison": {"field", "operator", "value", "values", "min", "max"},
    "all": {"conditions"},
    "any": {"conditions"},
    "not": {"condition"},
    "duration": {"duration", "condition"},
    "count_within": {"window", "min_count", "condition"},
    "consecutive": {"count", "condition"},
    "aggregate": {"function", "field", "window", "operator", "value", "min", "max"},
    "absence": {"duration", "streams"},
}
# The operand keys each operator uses.
OPERANDS = {
    **dict.fromkeys(("eq", "ne", "gt", "gte", "lt", "lte"), {"value"}),
    **dict.fromkeys(("in", "not_in"), {"values"}),
    "between": {"min", "max"},
    **dict.fromkeys(("exists", "not_exists"), set()),
}
SCOPE_KEYS = {"type", "device_ids", "group_id", "device_type_id", "labels", "application_id", "combine"}
ACTION_KEYS = {"type", "on", "severity", "integration_id", "command", "params", "timeout"}

# Matched with fullmatch: "$" would also match before a trailing newline.
_REF = re.compile(r"[A-Za-z0-9_-]{1,64}")
_FIELD_SEG = re.compile(r"[A-Za-z0-9_~-]+")  # "~": see METRIC_NAME
_STREAM_SEG = re.compile(r"[a-z0-9][a-z0-9_-]{0,62}")
_DURATION = re.compile(r"(?:[0-9]+(?:\.[0-9]+)?(?:ns|us|µs|ms|s|m|h))+")
_DURATION_PART = re.compile(r"([0-9]+(?:\.[0-9]+)?)(ns|us|µs|ms|s|m|h)")
_UNIT = {"ns": 1e-9, "us": 1e-6, "µs": 1e-6, "ms": 1e-3, "s": 1.0, "m": 60.0, "h": 3600.0}


@dataclass
class Problem:
    path: str
    message: str


class RuleDefinitionError(ValueError):
    def __init__(self, problems: list[Problem]) -> None:
        self.problems = problems
        super().__init__("; ".join(f"{p.path}: {p.message}" if p.path else p.message for p in problems))


def parse_duration(value: Any) -> float | None:
    """Seconds for a Go-style duration string ("90s", "1h30m"), else None."""
    if not isinstance(value, str) or not _DURATION.fullmatch(value):
        return None
    return sum(float(n) * _UNIT[u] for n, u in _DURATION_PART.findall(value))


def _is_number(v: Any) -> bool:
    """A number the engine can hold: a finite 64-bit float."""
    if not isinstance(v, int | float) or isinstance(v, bool):
        return False
    try:
        return math.isfinite(float(v))
    except OverflowError:
        return False


def _is_scalar(v: Any) -> bool:
    return _is_number(v) or isinstance(v, bool) or (isinstance(v, str) and len(v) <= 256)


def _valid_field(f: Any) -> bool:
    return isinstance(f, str) and 0 < len(f) <= 128 and all(_FIELD_SEG.fullmatch(s) for s in f.split("."))


def _valid_stream(s: Any) -> bool:
    if not isinstance(s, str) or not 0 < len(s) <= 128:
        return False
    parts = s.split(".")
    return len(parts) <= 8 and all(_STREAM_SEG.fullmatch(p) for p in parts)


def _valid_ref(v: Any) -> bool:
    return isinstance(v, str) and bool(_REF.fullmatch(v))


def _params_size(params: dict[str, Any]) -> int:
    """Compact UTF-8 size, as the engine measures it; over the limit when it cannot be encoded."""
    try:
        text = json.dumps(params, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
        return len(text.encode())
    except (ValueError, RecursionError):
        return MAX_PARAMS + 1


class _Validator:
    def __init__(self, allow_platform: bool) -> None:
        self.allow_platform = allow_platform
        self.problems: list[Problem] = []
        self.nodes = 0
        self.absence_seen = False
        self.read_streams: list[Any] = []  # streams named by absence nodes

    def add(self, path: str, message: str) -> None:
        self.problems.append(Problem(path, message))

    def unknown(self, path: str, obj: dict[str, Any], allowed: set[str]) -> None:
        for key in sorted(set(obj) - allowed):
            self.add(f"{path}.{key}" if path else key, "unknown field")

    def window(self, path: str, value: Any) -> None:
        seconds = parse_duration(value)
        if seconds is None or not MIN_WINDOW <= seconds <= MAX_WINDOW:
            self.add(path, "must be a duration between 1s and 24h0m0s")

    def rule(self, d: Any) -> None:
        if not isinstance(d, dict):
            self.add("", "a rule must be a JSON object")
            return
        self.unknown("", d, TOP_KEYS)
        if type(d.get("schema_version")) is not int or d["schema_version"] != SCHEMA_VERSION:
            self.add("schema_version", f"must be {SCHEMA_VERSION}")
        name = d.get("name")
        if not isinstance(name, str) or not name.strip() or len(name.strip()) > 200:
            self.add("name", "is required and at most 200 characters")
        if "description" in d and (not isinstance(d["description"], str) or len(d["description"]) > 2000):
            self.add("description", "is at most 2000 characters")
        if "enabled" in d and not isinstance(d["enabled"], bool):
            self.add("enabled", "must be true or false")
        if "severity" in d and d["severity"] not in SEVERITIES:
            self.add("severity", "must be info, warning or critical")
        self.scope(d.get("scope"))
        if "source" in d:
            src = d["source"]
            if not isinstance(src, dict):
                self.add("source", "must be an object")
            else:
                self.unknown("source", src, {"streams"})
                self.streams("source.streams", src.get("streams", []))
        if d.get("condition") is None:
            self.add("condition", "is required")
        else:
            self.node("condition", d["condition"], 1)
        self.application_streams(d)
        if d.get("resolve") is not None:
            self.absence_seen = False
            self.node("resolve", d["resolve"], 1)
            if self.absence_seen:
                self.add("resolve", "absence cannot be used in a resolve condition")
        for key in ("cooldown", "late_tolerance"):
            if key in d:
                seconds = parse_duration(d[key])
                if seconds is None or seconds > MAX_WINDOW:
                    self.add(key, "must be a duration between 0s and 24h0m0s")
        if "alerting" in d:
            self.alerting(d["alerting"])
        self.actions(d.get("actions", []))
        if isinstance(d.get("scope"), dict) and "combine" in d["scope"]:
            self.combined(d)

    def combined(self, d: dict[str, Any]) -> None:
        """A rule on several devices as one reads one number per field, taken at a fixed
        interval, so conditions on single messages mean nothing there."""
        if d["scope"].get("type") == "platform":
            self.add("scope.combine", "does not apply to a platform scope")
        if isinstance(d.get("alerting"), dict) and d["alerting"].get("mode") == "per_event":
            self.add("alerting.mode", "must be single when devices are combined")
        for i, a in enumerate(d["actions"] if isinstance(d.get("actions"), list) else []):
            if isinstance(a, dict) and a.get("type") == "command":
                self.add(f"actions[{i}].type", "a command needs one device, not combined devices")

        def walk(path: str, n: Any, depth: int = 1) -> None:
            if not isinstance(n, dict) or depth > MAX_DEPTH:
                return
            t, op = n.get("type"), n.get("operator")
            if t in ("absence", "consecutive", "count_within"):
                self.add(f"{path}.type", f"{t} does not apply to combined devices")
            elif t == "aggregate":
                if n.get("function") not in ("avg", "min", "max"):
                    # delta and rate too: a device that joins or goes silent changes the combined
                    # value without its metric changing.
                    self.add(f"{path}.function", f"{n.get('function')} does not apply to combined devices")
                if (parse_duration(n.get("window")) or 0) < MIN_COMBINED_WINDOW:
                    self.add(f"{path}.window", "must be at least 1m0s for combined devices")
            elif t == "comparison":
                if op in ("in", "not_in", "exists", "not_exists"):
                    self.add(f"{path}.operator", f"{op} does not apply to combined devices")
                elif op in ("eq", "ne") and not _is_number(n.get("value")):
                    self.add(f"{path}.value", "must be a number for combined devices")
            for i, c in enumerate(n["conditions"] if isinstance(n.get("conditions"), list) else []):
                walk(f"{path}.conditions[{i}]", c, depth + 1)
            walk(f"{path}.condition", n.get("condition"), depth + 1)

        walk("condition", d.get("condition"))
        walk("resolve", d.get("resolve"))

    def scope(self, s: Any) -> None:
        if not isinstance(s, dict):
            self.add("scope", "is required")
            return
        self.unknown("scope", s, SCOPE_KEYS)
        t = s.get("type")
        if t == "device":
            ids = s.get("device_ids")
            if not isinstance(ids, list) or not 0 < len(ids) <= MAX_DEVICES:
                self.add("scope.device_ids", f"needs 1 to {MAX_DEVICES} device ids")
            else:
                for i, v in enumerate(ids):
                    if not _valid_ref(v):
                        self.add(f"scope.device_ids[{i}]", "is not a valid id")
        elif t == "group":
            if not _valid_ref(s.get("group_id")):
                self.add("scope.group_id", "is required for a group scope")
        elif t == "device_type":
            if not _valid_ref(s.get("device_type_id")):
                self.add("scope.device_type_id", "is required for a device_type scope")
        elif t == "organization":
            pass
        elif t == "platform":
            if not self.allow_platform:
                self.add("scope.type", "platform rules are for platform administrators only")
        else:
            self.add("scope.type", "must be device, group, device_type, organization or platform")
        if "application_id" in s and not _valid_ref(s.get("application_id")):
            self.add("scope.application_id", "is not a valid id")
        if t != "device" and "device_ids" in s:
            self.add("scope.device_ids", "applies only to a device scope")
        if t != "group" and "group_id" in s:
            self.add("scope.group_id", "applies only to a group scope")
        if t != "device_type" and "device_type_id" in s:
            self.add("scope.device_type_id", "applies only to a device_type scope")
        if "combine" in s and s["combine"] not in COMBINES:
            self.add("scope.combine", "must be average or total")
        labels = s.get("labels")
        if labels is not None:
            if not isinstance(labels, dict) or len(labels) > 20:
                self.add("scope.labels", "at most 20 labels")
            elif any(
                not isinstance(k, str) or not 0 < len(k) <= 64 or not isinstance(v, str) or len(v) > 256
                for k, v in labels.items()
            ):
                self.add("scope.labels", "label keys are 1-64 characters, values are strings of at most 256")

    def streams(self, path: str, items: Any) -> None:
        if not isinstance(items, list):
            self.add(path, "must be a list")
            return
        if len(items) > 10:
            self.add(path, "at most 10 streams")
        for i, s in enumerate(items):
            if not _valid_stream(s):
                self.add(f"{path}[{i}]", "is not a valid stream name")

    def node(self, path: str, n: Any, depth: int) -> None:
        if not isinstance(n, dict):
            self.add(path, "must be a condition object")
            return
        self.nodes += 1
        if self.nodes == MAX_NODES + 1:
            self.add(path, f"the rule has more than {MAX_NODES} condition nodes")
        if depth > MAX_DEPTH:
            self.add(path, f"conditions are nested deeper than {MAX_DEPTH} levels")
            return
        t = n.get("type")
        if t is None:
            self.add(f"{path}.type", "is required")
            return
        if t not in NODE_TYPES:
            self.add(f"{path}.type", f'unknown node type "{t}"')
            return
        for key in sorted(set(n) - NODE_KEYS):
            self.add(f"{path}.{key}", "unknown field")
        for key in sorted((set(n) & NODE_KEYS) - ALLOWED[t] - {"type"}):
            self.add(f"{path}.{key}", f"does not apply to a {t} node")

        def child() -> None:
            self.node(f"{path}.condition", n.get("condition"), depth + 1)

        if t == "comparison":
            self.comparison(path, n)
        elif t in ("all", "any"):
            kids = n.get("conditions")
            if not isinstance(kids, list) or not 1 <= len(kids) <= 20:
                self.add(f"{path}.conditions", "needs 1 to 20 conditions")
            else:
                for i, c in enumerate(kids):
                    self.node(f"{path}.conditions[{i}]", c, depth + 1)
        elif t == "not":
            child()
        elif t == "duration":
            self.window(f"{path}.duration", n.get("duration"))
            child()
        elif t == "count_within":
            self.window(f"{path}.window", n.get("window"))
            mc = n.get("min_count")
            if not isinstance(mc, int) or isinstance(mc, bool) or not 1 <= mc <= 100000:
                self.add(f"{path}.min_count", "must be between 1 and 100000")
            child()
        elif t == "consecutive":
            c = n.get("count")
            if not isinstance(c, int) or isinstance(c, bool) or not 1 <= c <= 10000:
                self.add(f"{path}.count", "must be between 1 and 10000")
            child()
        elif t == "aggregate":
            self.window(f"{path}.window", n.get("window"))
            if n.get("function") not in FUNCTIONS:
                self.add(f"{path}.function", "must be avg, min, max, sum, count, delta or rate")
            if not _valid_field(n.get("field")):
                self.add(f"{path}.field", "must be a dotted field name")
            op = n.get("operator")
            if op in ("eq", "ne", "gt", "gte", "lt", "lte"):
                if not _is_number(n.get("value")):
                    self.add(f"{path}.value", "must be a number")
            elif op == "between":
                self.between(path, n)
            else:
                self.add(f"{path}.operator", "must be eq, ne, gt, gte, lt, lte or between for an aggregate")
            self.operands(path, n)
        elif t == "absence":
            self.absence_seen = True
            self.window(f"{path}.duration", n.get("duration"))
            if "streams" in n:
                self.streams(f"{path}.streams", n["streams"])
                if isinstance(n["streams"], list):
                    self.read_streams += n["streams"]

    def application_streams(self, d: dict[str, Any]) -> None:
        """A rule for one application reads only that application's streams: apps never
        publish meteor.* streams, so such a rule could never match (as the engine checks too)."""
        scope = d.get("scope")
        if not isinstance(scope, dict) or "application_id" not in scope:
            return
        src = d.get("source")
        sources = src.get("streams") if isinstance(src, dict) else None
        streams = (sources if isinstance(sources, list) and sources else [DEFAULT_STREAM]) + self.read_streams
        for s in streams:
            if isinstance(s, str) and (s == "meteor" or s.startswith("meteor.")):
                self.add(
                    "scope.application_id",
                    f"a rule for one application reads only that application's streams; "
                    f"{s!r} is a device stream (set source.streams)",
                )
                return

    def comparison(self, path: str, n: dict[str, Any]) -> None:
        if not _valid_field(n.get("field")):
            self.add(f"{path}.field", "must be a dotted field name")
        op = n.get("operator")
        if op in ("eq", "ne"):
            if not _is_scalar(n.get("value")):
                self.add(f"{path}.value", "must be a number, string or boolean")
        elif op in ("gt", "gte", "lt", "lte"):
            if not _is_number(n.get("value")):
                self.add(f"{path}.value", "must be a number")
        elif op == "between":
            self.between(path, n)
        elif op in ("in", "not_in"):
            vals = n.get("values")
            if not isinstance(vals, list) or not 1 <= len(vals) <= MAX_LIST_ITEMS:
                self.add(f"{path}.values", f"needs 1 to {MAX_LIST_ITEMS} values")
            else:
                for i, v in enumerate(vals):
                    if not _is_scalar(v):
                        self.add(f"{path}.values[{i}]", "must be a number, string or boolean")
        elif op in ("exists", "not_exists"):
            pass
        elif op is None:
            self.add(f"{path}.operator", "is required")
        else:
            self.add(f"{path}.operator", f'unknown operator "{op}"')
        self.operands(path, n)

    def operands(self, path: str, n: dict[str, Any]) -> None:
        """Refuse values the operator would ignore."""
        op = n.get("operator")
        if not isinstance(op, str) or op not in OPERANDS:
            return  # the operator itself is already reported
        for key in ("value", "values", "min", "max"):
            if key in n and key not in OPERANDS[op]:
                self.add(f"{path}.{key}", f"does not apply to {op}")

    def between(self, path: str, n: dict[str, Any]) -> None:
        lo, hi = n.get("min"), n.get("max")
        if not _is_number(lo) or not _is_number(hi):
            self.add(path, "between needs min and max")
        elif lo > hi:
            self.add(f"{path}.min", "must not be greater than max")

    def alerting(self, a: Any) -> None:
        if not isinstance(a, dict):
            self.add("alerting", "must be an object")
            return
        self.unknown("alerting", a, {"mode", "max_active"})
        mode, mx = a.get("mode", "single"), a.get("max_active", 10)
        if mode == "single":
            if "max_active" in a:
                self.add("alerting.max_active", "applies only to per_event mode")
        elif mode == "per_event":
            if not isinstance(mx, int) or isinstance(mx, bool) or not 1 <= mx <= 100:
                self.add("alerting.max_active", "must be between 1 and 100")
        else:
            self.add("alerting.mode", "must be single or per_event")

    def actions(self, acts: Any) -> None:
        if not isinstance(acts, list):
            self.add("actions", "must be a list")
            return
        if len(acts) > MAX_ACTIONS:
            self.add("actions", f"at most {MAX_ACTIONS} actions")
        alerts = 0
        for i, a in enumerate(acts):
            p = f"actions[{i}]"
            if not isinstance(a, dict):
                self.add(p, "must be an object")
                continue
            self.unknown(p, a, ACTION_KEYS)
            t = a.get("type")
            if t == "alert":
                alerts += 1
                if "severity" in a and a["severity"] not in SEVERITIES:
                    self.add(f"{p}.severity", "must be info, warning or critical")
            elif t in ("webhook", "notification"):
                if not _valid_ref(a.get("integration_id")):
                    self.add(f"{p}.integration_id", "is required")
            elif t == "command":
                c = a.get("command")
                if not isinstance(c, str) or not 0 < len(c) <= 64 or "~" in c or not _valid_field(c):
                    self.add(f"{p}.command", "is required (1-64 characters of a-z 0-9 . _ -)")
            elif t == "platform_event":
                pass
            else:
                self.add(f"{p}.type", "must be alert, webhook, command, notification or platform_event")
            if isinstance(a.get("on"), list) and len(a["on"]) != len({str(on) for on in a["on"]}):
                self.add(f"{p}.on", "must not repeat a transition")
            for on in a.get("on", []) if isinstance(a.get("on", []), list) else ["?"]:
                if on not in ("firing", "resolved"):
                    self.add(f"{p}.on", "entries must be firing or resolved")
            if "params" in a and (not isinstance(a["params"], dict) or _params_size(a["params"]) > MAX_PARAMS):
                self.add(f"{p}.params", "must be a JSON object of at most 4 KiB")
            if "timeout" in a:
                seconds = parse_duration(a["timeout"])
                if seconds is None or seconds > 60:
                    self.add(f"{p}.timeout", "must be between 0s and 60s")
        if alerts > 1:
            self.add("actions", "at most one alert action")


def _canonical(value: Any) -> Any:
    try:
        return str(uuid.UUID(value)) if isinstance(value, str) else value
    except ValueError:
        return value


def normalize_definition(definition: dict[str, Any]) -> dict[str, Any]:
    """The definition with every id in canonical (lowercase) form, because the engine compares
    ids as text. Whatever is not an id stays as it is, for validation to report."""
    out = dict(definition)
    if isinstance(out.get("scope"), dict):
        scope = out["scope"] = dict(out["scope"])
        for key in ("group_id", "device_type_id", "application_id"):
            if key in scope:
                scope[key] = _canonical(scope[key])
        if isinstance(scope.get("device_ids"), list):
            scope["device_ids"] = [_canonical(v) for v in scope["device_ids"]]
    if isinstance(out.get("actions"), list):
        out["actions"] = [
            {**a, "integration_id": _canonical(a["integration_id"])}
            if isinstance(a, dict) and "integration_id" in a
            else a
            for a in out["actions"]
        ]
    return out


def scope_problems(scope: Any) -> list[Problem]:
    """Problems of an organization rule's scope alone (a rule still being written)."""
    v = _Validator(allow_platform=False)
    v.scope(scope)
    return v.problems


def stream_warnings(definition: Any, *, app_events: bool = False) -> list[Problem]:
    """Streams the definition names that the rule engine does not receive.

    A warning, not an error: the rule is valid and saved, it just cannot work as
    written yet. Only the places that name streams are read (source.streams and
    absence nodes), to the validator's depth. ``app_events``: application streams
    (any name outside ``meteor.*``) reach the engine.
    """
    if not isinstance(definition, dict):
        return []
    found: list[Problem] = []

    def is_app(s: str) -> bool:
        return s != "meteor" and not s.startswith("meteor.")

    def unreceived(items: Any) -> list[tuple[int, bool]]:
        """(index, is an application stream) of each stream the engine does not receive."""
        if not isinstance(items, list):
            return []
        return [
            (i, is_app(s))
            for i, s in enumerate(items)
            if isinstance(s, str) and s not in ENGINE_STREAMS and not (app_events and is_app(s))
        ]

    def nodes(path: str, n: Any, depth: int) -> list[tuple[str, dict[str, Any]]]:
        if not isinstance(n, dict) or depth > MAX_DEPTH:
            return []
        out = [(path, n)]
        if isinstance(n.get("condition"), dict):
            out += nodes(f"{path}.condition", n["condition"], depth + 1)
        if isinstance(n.get("conditions"), list):
            for i, c in enumerate(n["conditions"][:50]):
                out += nodes(f"{path}.conditions[{i}]", c, depth + 1)
        return out

    absences = [
        (path, n)
        for key in ("condition", "resolve")
        for path, n in nodes(key, definition.get(key), 1)
        if n.get("type") == "absence"
    ]
    source = definition.get("source")
    source_streams = source.get("streams") if isinstance(source, dict) else None
    scope = definition.get("scope")
    has_app = isinstance(scope, dict) and bool(scope.get("application_id"))
    # An absence for one application starts only with that application's events, so
    # while they never arrive it never fires (and never fires everywhere).
    app_absence_message = UNRECEIVED_APP_STREAM if has_app else UNRECEIVED_APP_ABSENCE
    # An absence without its own streams (or with an empty list) waits for the rule's sources.
    absence_on_sources = any(not n.get("streams") for _, n in absences)
    for i, app in unreceived(source_streams):
        if app:
            message = app_absence_message if absence_on_sources else UNRECEIVED_APP_STREAM
        else:
            message = UNRECEIVED_ABSENCE if absence_on_sources else UNRECEIVED_STREAM
        found.append(Problem(f"source.streams[{i}]", message))

    def app_streams(items: Any) -> list[int]:
        """Indexes of application streams the engine receives (app events on)."""
        if not app_events or has_app or not isinstance(items, list):
            return []
        return [i for i, s in enumerate(items) if isinstance(s, str) and is_app(s)]

    if absence_on_sources:
        for i in app_streams(source_streams):
            found.append(Problem(f"source.streams[{i}]", APP_ABSENCE_EVERY_DEVICE))
    for path, n in absences:
        for i in app_streams(n.get("streams")):
            found.append(Problem(f"{path}.streams[{i}]", APP_ABSENCE_EVERY_DEVICE))
        for i, app in unreceived(n.get("streams")):
            found.append(Problem(f"{path}.streams[{i}]", app_absence_message if app else UNRECEIVED_ABSENCE))
    return found


def validate_definition(definition: Any, *, allow_platform: bool = False) -> dict[str, Any]:
    """Return the definition unchanged if valid, else raise RuleDefinitionError with every problem."""
    v = _Validator(allow_platform)
    v.rule(definition)
    if v.problems:
        raise RuleDefinitionError(v.problems)
    return definition


def severity_of(definition: dict[str, Any]) -> str:
    return definition.get("severity") or "warning"


def condition_hash(definition: dict[str, Any]) -> str:
    """Fingerprint of what shapes evaluation state, for display (the engine computes its own)."""
    shape = {k: definition.get(k) for k in ("condition", "resolve", "scope")}
    scope = definition.get("scope") or {}
    if isinstance(scope.get("device_ids"), list):  # a set: its order changes nothing
        shape["scope"] = {**scope, "device_ids": sorted(set(scope["device_ids"]))}
    shape["streams"] = sorted(set((definition.get("source") or {}).get("streams") or [DEFAULT_STREAM]))
    # The effective settings, so spelling out a default changes nothing.
    alerting = definition.get("alerting") or {}
    if alerting.get("mode") == "per_event":
        shape["alerting"] = {"mode": "per_event", "max_active": alerting.get("max_active", 10)}
    return hashlib.sha256(json.dumps(shape, sort_keys=True).encode()).hexdigest()[:24]
