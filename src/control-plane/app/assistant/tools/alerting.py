"""Write tools: alert rules, alerts and silences."""

from __future__ import annotations

import uuid
from contextlib import suppress
from datetime import timedelta
from typing import Any, Literal

from pydantic import Field

from app.assistant.tools.base import (
    Done,
    Proposal,
    ToolArgs,
    ToolContext,
    WriteTool,
    find_channels,
    find_device,
    find_group,
    find_rule,
    find_type,
)
from app.core.exceptions import AppError, ConflictError, NotFoundError, ValidationAppError
from app.rules.definition import parse_duration, severity_of
from app.rules.schemas import LiveCondition, SilenceCreate

_WORDS = {"gt": "above", "gte": "at least", "lt": "below", "lte": "at most", "eq": "equal to", "ne": "not equal to"}


class RuleParts(ToolArgs):
    conditions: list[LiveCondition] | None = Field(
        default=None, min_length=1, max_length=10, description="Each compares one metric field with a number"
    )
    match: Literal["all", "any"] | None = Field(default=None, description="How several conditions combine")
    for_minutes: float | None = Field(
        default=None, ge=0, le=1440, description="How long the conditions must hold before the alert. 0: at once"
    )
    no_data_minutes: float | None = Field(
        default=None, ge=1, le=1440, description="Instead of conditions: alert when a device sends nothing this long"
    )
    severity: Literal["info", "warning", "critical"] | None = None
    channels: list[str] | None = Field(
        default=None, max_length=10, description="Names of notification channels to tell. Empty: none"
    )


class CreateRuleArgs(RuleParts):
    name: str = Field(min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    devices: list[str] | None = Field(
        default=None, max_length=25, description="Only these devices. Leave out devices, group and type for all"
    )
    group: str | None = Field(default=None, max_length=200, description="Only this device group")
    type: str | None = Field(default=None, max_length=200, description="Only this device type")


class UpdateRuleArgs(RuleParts):
    rule: str = Field(max_length=200, description="Rule: name or id")
    new_name: str | None = Field(default=None, min_length=1, max_length=200)


class RuleSwitchArgs(ToolArgs):
    rule: str = Field(max_length=200, description="Rule: name or id")
    enabled: bool


class AcknowledgeArgs(ToolArgs):
    alert_ids: list[uuid.UUID] = Field(min_length=1, max_length=25)


class SilenceArgs(ToolArgs):
    rule: str | None = Field(default=None, max_length=200, description="Only this rule: name or id")
    device: str | None = Field(default=None, max_length=200, description="Only this device: name or id")
    hours: float = Field(gt=0, le=24 * 30)
    comment: str | None = Field(default=None, max_length=500)


class EndSilenceArgs(ToolArgs):
    silence_id: uuid.UUID


# ---- building and describing a rule -------------------------------------------------


def _minutes(minutes: float) -> str:
    seconds = round(minutes * 60)
    return f"{seconds // 60}m" if seconds % 60 == 0 else f"{seconds}s"


def _condition(ctx: ToolContext, args: RuleParts, old: dict[str, Any] | None) -> dict[str, Any]:
    """The rule's condition node. ``old``: the condition being changed, for what is not given."""
    if args.no_data_minutes is not None:
        if args.conditions:
            raise ValidationAppError("invalid_rule", "Use either conditions or no_data_minutes, not both.")
        return {"type": "absence", "duration": _minutes(args.no_data_minutes)}
    hold = old.get("duration") if old and old["type"] == "duration" else None
    inner = old["condition"] if hold else old
    if args.conditions:
        known = {metric.field for metric in ctx.services.rules.list_metrics(**ctx.who)}
        unknown = sorted({item.field for item in args.conditions} - known)
        if unknown:
            raise ValidationAppError(
                "unknown_metric", f"No device reports {', '.join(unknown)}. See list_metrics for the field names."
            )
        nodes = [_comparison(item) for item in args.conditions]
        match = args.match or (inner["type"] if inner and inner["type"] in ("all", "any") else "all")
        inner = nodes[0] if len(nodes) == 1 else {"type": match, "conditions": nodes}
    elif args.match and inner and inner["type"] in ("all", "any"):
        inner = {**inner, "type": args.match}
    if inner is None:
        raise ValidationAppError("invalid_rule", "Say when to alert: conditions or no_data_minutes.")
    if args.for_minutes is not None:
        hold = _minutes(args.for_minutes) if args.for_minutes else None
    elif old is None:
        hold = "5m"
    if hold and inner["type"] == "absence":
        raise ValidationAppError("invalid_rule", "for_minutes does not go with a no-data rule; use no_data_minutes.")
    return {"type": "duration", "duration": hold, "condition": inner} if hold else inner


def _comparison(item: LiveCondition) -> dict[str, Any]:
    node = {"type": "comparison", "field": item.field, "operator": item.operator}
    if item.operator == "between":
        return {**node, "min": item.value, "max": item.max}
    return {**node, "value": item.value}


def describe(node: dict[str, Any], labels: dict[str, str]) -> str:
    """A condition in words, for the card."""
    kind = node["type"]
    if kind == "absence":
        return f"no data for {_words_of(node['duration'])}"
    if kind == "duration":
        return f"{describe(node['condition'], labels)}, for {_words_of(node['duration'])}"
    if kind in ("all", "any"):
        return (" and " if kind == "all" else " or ").join(describe(child, labels) for child in node["conditions"])
    if kind == "comparison":
        name = labels.get(node["field"], node["field"])
        if node["operator"] == "between":
            return f"{name} between {_number(node['min'])} and {_number(node['max'])}"
        if node["operator"] in _WORDS and isinstance(node.get("value"), int | float):
            return f"{name} {_WORDS[node['operator']]} {_number(node['value'])}"
    return "a condition that only the rule editor shows in full"


def _number(value: float) -> str:
    """In full: a card that rounds would hide a change."""
    return str(int(value)) if float(value).is_integer() else str(value)


def _words_of(duration: str) -> str:
    seconds = parse_duration(duration) or 0
    for size, name in ((3600, "hour"), (60, "minute"), (1, "second")):
        if seconds >= size and seconds % size == 0:
            count = int(seconds // size)
            return f"{count} {name}{'' if count == 1 else 's'}"
    return duration


def _labels(ctx: ToolContext) -> dict[str, str]:
    return {
        metric.field: f"{metric.label} ({metric.unit})" if metric.unit else metric.label
        for metric in ctx.services.rules.list_metrics(**ctx.who)
    }


def _notify(channels: list[Any], old: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The channel actions, keeping the settings of those that stay."""
    actions: list[dict[str, Any]] = []
    for channel in channels:
        # A channel may have one action for firing and another for resolved.
        actions += [action for action in old if action.get("integration_id") == str(channel.id)] or [
            {
                "type": "webhook" if channel.kind == "webhook" else "notification",
                "integration_id": str(channel.id),
                "on": ["firing", "resolved"],
            }
        ]
    return actions


def which_rule(ctx: ToolContext, rule: Any) -> list[tuple[str, str]]:
    """Names are not unique: with a namesake, what tells this rule apart."""
    same = [other for other in ctx.services.rules.list_rules(**ctx.who, limit=500) if other.name == rule.name]
    if len(same) < 2:
        return []
    return [("Rule", f"created {rule.created_at:%Y-%m-%d %H:%M} UTC, {'on' if rule.enabled else 'off'}")]


def _commands(definition: dict[str, Any]) -> list[tuple[str, str]]:
    """What the rule does to devices. Only the rule editor sets it, but the card must say it."""
    commands = [action.get("command") for action in definition.get("actions", []) if action["type"] == "command"]
    if not commands:
        return []
    return [("Commands", f"This rule also runs on the device: {', '.join(str(command) for command in commands)}")]


def _reads_streams(node: dict[str, Any]) -> bool:
    children = [*node.get("conditions", []), *([node["condition"]] if "condition" in node else [])]
    return bool(node.get("streams")) or any(_reads_streams(child) for child in children)


def _channel_names(channels: list[Any]) -> str:
    return (
        ", ".join(f"{channel.name} ({channel.kind}{'' if channel.enabled else ', off'})" for channel in channels)
        or "nobody (the alert only shows in the console)"
    )


def _scope(ctx: ToolContext, args: CreateRuleArgs) -> tuple[dict[str, Any], str]:
    if sum(bool(part) for part in (args.devices, args.group, args.type)) > 1:
        raise ValidationAppError("invalid_rule", "Use only one of devices, group and type.")
    if args.devices:
        devices = [find_device(ctx, name) for name in dict.fromkeys(args.devices)]
        scope = {"type": "device", "device_ids": [str(device.id) for device in devices]}
        return scope, ", ".join(device.name for device in devices)
    if args.group:
        group = find_group(ctx, args.group)
        return {"type": "group", "group_id": str(group.id)}, f"group {group.name}"
    if args.type:
        kind = find_type(ctx, args.type)
        return {"type": "device_type", "device_type_id": str(kind.id)}, f"type {kind.name}"
    return {"type": "organization"}, "all devices, new ones too"


# ---- rules -----------------------------------------------------------------------------


def create_rule(ctx: ToolContext, args: CreateRuleArgs) -> Proposal:
    rules = ctx.services.rules
    scope, scope_words = _scope(ctx, args)
    channels = find_channels(ctx, args.channels or [])
    definition = {
        "schema_version": 1,
        "name": args.name,
        **({"description": args.description} if args.description else {}),
        "severity": args.severity or "warning",
        "scope": scope,
        "condition": _condition(ctx, args, None),
        # As the rule editor does: values that go up and down must not alert each time.
        **({"cooldown": "10m"} if args.conditions else {}),
        "actions": [{"type": "alert"}, *_notify(channels, [])],
    }
    definition = rules.check_new_rule(**ctx.who, definition=definition)
    now = rules.preview_devices(**ctx.who, definition=definition).total
    same_name = any(rule.name.casefold() == args.name.casefold() for rule in rules.list_rules(**ctx.who, limit=500))
    return Proposal(
        title=f"Create rule “{args.name}”",
        fields=[
            ("Alert when", describe(definition["condition"], _labels(ctx))),
            ("Devices", f"{scope_words} ({now} now)"),
            *([("Description", args.description)] if args.description else []),
            *([("Pause", "no new alert for 10 minutes after one on the same device")] if args.conditions else []),
            ("Severity", definition["severity"]),
            ("Notify", _channel_names(channels)),
            *([("Note", "There already is a rule with this name.")] if same_name else []),
        ],
        arguments={"definition": definition},
    )


def apply_create_rule(ctx: ToolContext, stored: dict[str, Any]) -> Done:
    rule = ctx.services.rules.create_rule(**ctx.who, definition=stored["definition"])
    return Done({"rule_id": rule.id, "name": rule.name}, path=f"/rules/{rule.id}")


def update_rule(ctx: ToolContext, args: UpdateRuleArgs) -> Proposal:
    rules = ctx.services.rules
    rule = find_rule(ctx, args.rule)
    old = rules.definition_of(rule)
    new = {**old, "enabled": rule.enabled}
    fields: list[tuple[str, str | list[str]]] = []

    def change(label: str, before: str, after: str) -> None:
        if before != after:
            fields.append((label, f"{before} → {after}"))

    if args.new_name:
        new["name"] = args.new_name
        change("Name", rule.name, args.new_name)
    if args.severity:
        new["severity"] = args.severity
        change("Severity", severity_of(old), args.severity)
        # An action's own severity would win over the rule's.
        new["actions"] = [
            {key: value for key, value in action.items() if key != "severity"}
            for action in old.get("actions") or [{"type": "alert"}]
        ]
        if not fields and any("severity" in action for action in old.get("actions") or []):
            fields.append(("Severity", f"{args.severity} for every action of the rule"))
    asked = (args.conditions, args.match, args.for_minutes, args.no_data_minutes)
    if any(part is not None for part in asked):
        if old.get("source") or old["scope"].get("application_id") or _reads_streams(old["condition"]):
            raise ValidationAppError(
                "use_rule_editor", "This rule reads an application's data. Its condition is changed in the rule editor."
            )
        new["condition"] = _condition(ctx, args, old["condition"])
        combine = old["scope"].get("combine")
        if combine and new["condition"] != old["condition"]:
            fields.append(("Compares", f"the {combine} of all its devices together, not each device"))
        labels = _labels(ctx)
        change("Alert when", describe(old["condition"], labels), describe(new["condition"], labels))
        if args.conditions or args.no_data_minutes is not None:
            if new.pop("resolve", None):
                # It belonged to the old limits.
                fields.append(("Resolve limit", "removed: alerts resolve when the condition ends"))
        if new["condition"] != old["condition"]:
            fields.append(("Open alerts", "resolve now, and fire again if the new condition holds"))
    if args.channels is not None:
        actions = new.get("actions") or [{"type": "alert"}]
        before = {action["integration_id"] for action in actions if "integration_id" in action}
        channels = find_channels(ctx, args.channels)
        new["actions"] = [a for a in actions if "integration_id" not in a] + _notify(channels, actions)
        known = [c for c in rules.list_integrations(**ctx.who) if str(c.id) in before]
        change("Notify", _channel_names(known), _channel_names(channels))
    if not fields:
        raise ValidationAppError("no_change", "The rule already is like that.")
    definition = rules.check_rule_change(**ctx.who, rule_id=rule.id, definition=new)
    return Proposal(
        title=f"Change rule “{rule.name}”",
        fields=[*which_rule(ctx, rule), *fields, *_commands(definition)],
        danger=bool(_commands(definition)),
        arguments={"rule_id": str(rule.id), "version": rule.current_version, "definition": definition},
    )


def apply_update_rule(ctx: ToolContext, stored: dict[str, Any]) -> Done:
    rule_id = uuid.UUID(stored["rule_id"])
    rule = ctx.services.rules.get_rule(**ctx.who, rule_id=rule_id)
    # The whole definition is saved, so a change made in between would be undone.
    if rule.current_version != stored["version"] or rule.enabled != stored["definition"]["enabled"]:
        raise ConflictError("rule_version_conflict", "The rule was changed in the meantime. Ask again.")
    rule = ctx.services.rules.update_rule(**ctx.who, rule_id=rule_id, definition=stored["definition"])
    return Done({"rule_id": rule.id, "name": rule.name, "version": rule.current_version}, path=f"/rules/{rule.id}")


def set_rule_enabled(ctx: ToolContext, args: RuleSwitchArgs) -> Proposal:
    rule = find_rule(ctx, args.rule)
    if rule.enabled == args.enabled:
        raise ValidationAppError("no_change", f"The rule is already {'on' if args.enabled else 'off'}.")
    definition = ctx.services.rules.check_rule_change(**ctx.who, rule_id=rule.id)
    commands = _commands(definition) if args.enabled else []
    effect = (
        "It starts to watch its devices."
        if args.enabled
        else "It stops watching. Its open alerts resolve, without a notification."
    )
    return Proposal(
        title=f"Turn {'on' if args.enabled else 'off'} rule “{rule.name}”",
        fields=[*which_rule(ctx, rule), ("Effect", effect), *commands],
        danger=bool(commands),
        arguments={"rule_id": str(rule.id), "enabled": args.enabled},
    )


def apply_set_rule_enabled(ctx: ToolContext, stored: dict[str, Any]) -> Done:
    rule = ctx.services.rules.set_enabled(**ctx.who, rule_id=uuid.UUID(stored["rule_id"]), enabled=stored["enabled"])
    return Done({"rule_id": rule.id, "enabled": rule.enabled}, path=f"/rules/{rule.id}")


# ---- alerts ------------------------------------------------------------------------------


def acknowledge_alerts(ctx: ToolContext, args: AcknowledgeArgs) -> Proposal:
    lines, ids = [], []
    for alert_id in dict.fromkeys(args.alert_ids):
        alert, device_name, _events = ctx.services.rules.get_alert(**ctx.who, alert_id=alert_id)
        if alert.status != "firing":
            continue
        ids.append(str(alert.id))
        lines.append(f"{alert.rule_name} on {device_name}")
    if not ids:
        raise ValidationAppError("no_change", "None of these alerts is firing.")
    return Proposal(
        title=f"Acknowledge {len(ids)} alert{'' if len(ids) == 1 else 's'}",
        fields=[("Alerts", lines)],
        arguments={"alert_ids": ids},
    )


def apply_acknowledge_alerts(ctx: ToolContext, stored: dict[str, Any]) -> Done:
    done, problems = 0, []
    for alert_id in stored["alert_ids"]:
        try:
            ctx.services.rules.acknowledge(**ctx.who, alert_id=uuid.UUID(alert_id))
            done += 1
        except AppError as exc:
            problems.append(exc)
    if not done:
        raise problems[0]
    note = f"{len(problems)} not acknowledged: {problems[0].message}" if problems else None
    return Done({"acknowledged": done, "problems": note}, path="/alerts", note=note)


def silence_alerts(ctx: ToolContext, args: SilenceArgs) -> Proposal:
    rule = find_rule(ctx, args.rule) if args.rule else None
    device = find_device(ctx, args.device) if args.device else None
    if device is None and not ctx.sees_all_devices:
        raise ValidationAppError("invalid_silence", "Name a device: your role covers only some device groups.")
    minutes = max(1, round(args.hours * 60))
    return Proposal(
        title="Silence alerts",
        fields=[
            ("Rule", rule.name if rule else "every rule"),
            ("Device", device.name if device else "every device"),
            ("For", _words_of(f"{minutes}m")),
            *([("Comment", args.comment)] if args.comment else []),
            ("Effect", "Alerts are still recorded, but nobody is notified."),
        ],
        arguments={
            "rule_id": str(rule.id) if rule else None,
            "device_id": str(device.id) if device else None,
            "minutes": minutes,
            "comment": args.comment,
        },
    )


def apply_silence_alerts(ctx: ToolContext, stored: dict[str, Any]) -> Done:
    silence = ctx.services.rules.create_silence(
        **ctx.who,
        payload=SilenceCreate(
            rule_id=stored["rule_id"],
            device_id=stored["device_id"],
            comment=stored["comment"],
            ends_at=ctx.now + timedelta(minutes=stored["minutes"]),
        ),
    )
    return Done({"silence_id": silence.id, "ends_at": silence.ends_at}, path="/alerts")


def end_silence(ctx: ToolContext, args: EndSilenceArgs) -> Proposal:
    silences = ctx.services.rules.list_silences(**ctx.who)
    silence = next((item for item in silences if item.id == args.silence_id), None)
    if silence is None:
        raise AppError("silence_not_found", "This silence does not exist or has ended.", status_code=404)
    rule, device = "every rule", "every device"
    if silence.rule_id:
        rule = "a deleted rule"
        with suppress(NotFoundError):
            rule = ctx.services.rules.get_rule(**ctx.who, rule_id=silence.rule_id).name
    if silence.device_id:
        device = "a device you cannot see"
        with suppress(NotFoundError):
            device = ctx.services.fleet.get_device(**ctx.who, device_id=silence.device_id).name
    return Proposal(
        title="End a silence now",
        fields=[
            ("Rule", rule),
            ("Device", device),
            ("Would end", f"{silence.ends_at:%Y-%m-%d %H:%M} UTC"),
            *([("Comment", silence.comment)] if silence.comment else []),
        ],
        arguments={"silence_id": str(silence.id)},
    )


def apply_end_silence(ctx: ToolContext, stored: dict[str, Any]) -> Done:
    ctx.services.rules.delete_silence(**ctx.who, silence_id=uuid.UUID(stored["silence_id"]))
    return Done({"ended": True}, path="/alerts")


TOOLS = [
    WriteTool(
        "create_rule",
        "Propose a new alert rule on device metrics, or on devices that stop sending data (offline). "
        "By default conditions must hold for 5 minutes. Rules on application data are made in the rule editor.",
        CreateRuleArgs,
        create_rule,
        "rule.create",
        apply=apply_create_rule,
    ),
    WriteTool(
        "update_rule",
        "Propose a change to an alert rule. Give only what changes. conditions and channels replace the old ones.",
        UpdateRuleArgs,
        update_rule,
        "rule.update",
        apply=apply_update_rule,
    ),
    WriteTool(
        "set_rule_enabled",
        "Propose to turn an alert rule on or off.",
        RuleSwitchArgs,
        set_rule_enabled,
        "rule.update",
        apply=apply_set_rule_enabled,
    ),
    WriteTool(
        "acknowledge_alerts",
        "Propose to acknowledge firing alerts. Get their ids from list_alerts.",
        AcknowledgeArgs,
        acknowledge_alerts,
        "alert.acknowledge",
        apply=apply_acknowledge_alerts,
    ),
    WriteTool(
        "silence_alerts",
        "Propose to stop notifications for a while, for a rule, a device, both or everything.",
        SilenceArgs,
        silence_alerts,
        "alert.silence",
        apply=apply_silence_alerts,
    ),
    WriteTool(
        "end_silence",
        "Propose to end a silence early. Get its id from list_silences.",
        EndSilenceArgs,
        end_silence,
        "alert.silence",
        apply=apply_end_silence,
    ),
]
