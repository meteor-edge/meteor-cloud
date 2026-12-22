"""Read tools: rules, alerts, deployments and artifacts."""

from __future__ import annotations

import uuid
from typing import Any, Literal

from pydantic import Field

from app.assistant.tools.base import (
    PAGE_SIZE,
    NoArgs,
    Tool,
    ToolArgs,
    ToolContext,
    find_device,
    find_rule,
    pick,
)


class ListRulesArgs(ToolArgs):
    enabled: bool | None = None
    page: int = Field(default=1, ge=1, le=1000)


class RuleArgs(ToolArgs):
    rule: str = Field(max_length=200, description="Rule: name or id")


class ListAlertsArgs(ToolArgs):
    active: bool | None = Field(default=None, description="true: firing or acknowledged now. false: resolved")
    severity: Literal["info", "warning", "critical"] | None = None
    device: str | None = Field(default=None, max_length=200, description="Device: name or id")
    rule: str | None = Field(default=None, max_length=200, description="Rule: name or id")


class AlertArgs(ToolArgs):
    alert_id: uuid.UUID


class SilencesArgs(ToolArgs):
    include_expired: bool = False


class ListDeploymentsArgs(ToolArgs):
    status: Literal["in_progress", "completed", "failed", "paused", "cancelled"] | None = None
    artifact: str | None = Field(default=None, max_length=200, description="Artifact name")
    device: str | None = Field(default=None, max_length=200, description="Device: name or id")
    page: int = Field(default=1, ge=1, le=10_000)


class DeploymentArgs(ToolArgs):
    deployment_id: uuid.UUID


class ListArtifactsArgs(ToolArgs):
    search: str | None = Field(default=None, max_length=200)
    page: int = Field(default=1, ge=1, le=10_000)


def list_rules(ctx: ToolContext, args: ListRulesArgs) -> dict[str, Any]:
    rules = ctx.services.rules.list_rules(
        **ctx.who, enabled=args.enabled, limit=PAGE_SIZE + 1, offset=(args.page - 1) * PAGE_SIZE
    )
    return {
        "page": args.page,
        "more": len(rules) > PAGE_SIZE,
        "rules": [pick(rule, "id", "name", "enabled", "severity", "scope_type") for rule in rules[:PAGE_SIZE]],
    }


def get_rule(ctx: ToolContext, args: RuleArgs) -> dict[str, Any]:
    rule = find_rule(ctx, args.rule)
    return {
        **pick(rule, "id", "name", "enabled", "severity", "created_at", "updated_at"),
        "definition": _without_params(ctx.services.rules.definition_of(rule)),
    }


def _without_params(definition: dict[str, Any]) -> dict[str, Any]:
    """An action's params go into a webhook's body, so they may hold a key. Only their names are shown."""
    actions = [
        {**action, "params": sorted(action["params"])} if isinstance(action.get("params"), dict) else action
        for action in definition.get("actions") or []
    ]
    return {**definition, "actions": actions}


def _alert(alert: Any, device_name: str) -> dict[str, Any]:
    return {
        "device": device_name,
        **pick(
            alert,
            "id",
            "rule_name",
            "severity",
            "status",
            "silenced",
            "fired_at",
            "acknowledged_at",
            "resolved_at",
            "resolve_reason",
            "trigger_values",
        ),
    }


def list_alerts(ctx: ToolContext, args: ListAlertsArgs) -> dict[str, Any]:
    rows = ctx.services.rules.list_alerts(
        **ctx.who,
        active=args.active,
        severity=args.severity,
        device_id=find_device(ctx, args.device).id if args.device else None,
        rule_id=find_rule(ctx, args.rule).id if args.rule else None,
        limit=PAGE_SIZE + 1,
    )
    return {"more": len(rows) > PAGE_SIZE, "alerts": [_alert(alert, name) for alert, name in rows[:PAGE_SIZE]]}


def get_alert(ctx: ToolContext, args: AlertArgs) -> dict[str, Any]:
    alert, device_name, events = ctx.services.rules.get_alert(**ctx.who, alert_id=args.alert_id)
    return {
        **_alert(alert, device_name),
        "events": [pick(event, "transition", "at", "reason", "values") for event in events[-PAGE_SIZE:]],
    }


def alert_summary(ctx: ToolContext, _args: NoArgs) -> dict[str, Any]:
    return pick(ctx.services.rules.alert_summary(**ctx.who), "firing", "acknowledged", "devices", "by_severity")


def list_silences(ctx: ToolContext, args: SilencesArgs) -> dict[str, Any]:
    silences = ctx.services.rules.list_silences(**ctx.who, include_expired=args.include_expired)
    return {
        "total": len(silences),
        "silences": [
            pick(silence, "id", "rule_id", "device_id", "comment", "starts_at", "ends_at")
            for silence in silences[:PAGE_SIZE]
        ],
    }


def list_notification_channels(ctx: ToolContext, _args: NoArgs) -> dict[str, Any]:
    # Webhook addresses often hold a secret, so only names and kinds.
    channels = ctx.services.rules.list_integrations(**ctx.who)
    return {
        "total": len(channels),
        "channels": [pick(channel, "id", "name", "kind", "enabled") for channel in channels[:PAGE_SIZE]],
    }


def _deployment(deployment: Any) -> dict[str, Any]:
    # Not spec or overrides: they can hold environment variables.
    artifact = deployment.artifact
    return {
        **pick(
            deployment,
            "id",
            "name",
            "kind",
            "status",
            "rolled_back",
            "rollback_of_deployment_id",
            "uninstalled_at",
            "created_at",
        ),
        "artifact": f"{artifact.name} {artifact.version}" if artifact else None,
        "devices": {key: value for key, value in deployment.counts.model_dump().items() if value},
    }


def list_deployments(ctx: ToolContext, args: ListDeploymentsArgs) -> dict[str, Any]:
    page = ctx.services.deployments.list_deployments(
        **ctx.who,
        status=args.status,
        artifact_name=args.artifact or None,
        device_id=find_device(ctx, args.device).id if args.device else None,
        page=args.page,
        page_size=PAGE_SIZE,
    )
    return {"total": page.total, "page": args.page, "deployments": [_deployment(item) for item in page.items]}


def get_deployment(ctx: ToolContext, args: DeploymentArgs) -> dict[str, Any]:
    deployment = ctx.services.deployments.get_deployment(**ctx.who, deployment_id=args.deployment_id)
    devices = deployment.devices or []
    # Problems first: a long list is cut at the end.
    order = {"failed": 0, "timed_out": 0, "updating": 1, "queued": 2, "pending": 2}
    return {
        **_deployment(deployment),
        "paused_reason": (deployment.rollout.get("state") or {}).get("paused_reason"),
        "device_results": [
            pick(
                device,
                "device_name",
                "status",
                "progress_percent",
                "health",
                "last_error",
                "reported_at",
                "device_last_seen_at",
            )
            for device in sorted(devices, key=lambda item: order.get(item.status, 3))[:PAGE_SIZE]
        ],
    }


def list_artifacts(ctx: ToolContext, args: ListArtifactsArgs) -> dict[str, Any]:
    page = ctx.services.artifacts.list_packages(
        **ctx.who, search=args.search or None, page=args.page, page_size=PAGE_SIZE
    )
    return {
        "total": page.total,
        "page": args.page,
        "artifacts": [
            {
                **pick(item, "name", "kind", "version_count", "device_count"),
                "latest": pick(item.latest, "id", "version", "description", "image_ref", "created_at"),
            }
            for item in page.items
        ],
    }


TOOLS = [
    Tool("list_rules", "Alert rules.", ListRulesArgs, list_rules, "rule.read"),
    Tool("get_rule", "One alert rule with its full definition.", RuleArgs, get_rule, "rule.read"),
    Tool("alert_summary", "How many alerts are firing or acknowledged now.", NoArgs, alert_summary, "alert.read"),
    Tool("list_alerts", "Alerts, newest first.", ListAlertsArgs, list_alerts, "alert.read"),
    Tool("get_alert", "One alert with its history.", AlertArgs, get_alert, "alert.read"),
    Tool("list_silences", "Silences: alerts muted for a while.", SilencesArgs, list_silences, "alert.read"),
    Tool(
        "list_notification_channels",
        "Where alerts can be sent: email, Telegram, Slack and webhook channels.",
        NoArgs,
        list_notification_channels,
        "rule.read",
    ),
    Tool(
        "list_deployments",
        "Software deployments, newest first, with device counts by result.",
        ListDeploymentsArgs,
        list_deployments,
        "deployment.read",
    ),
    Tool(
        "get_deployment",
        "One deployment with the result and error of each device, failures first.",
        DeploymentArgs,
        get_deployment,
        "deployment.read",
    ),
    Tool(
        "list_artifacts",
        "Software in the catalog that can be deployed, with the latest version.",
        ListArtifactsArgs,
        list_artifacts,
        "artifact.read",
    ),
]
