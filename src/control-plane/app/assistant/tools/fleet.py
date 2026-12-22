"""Read tools: devices, their readings, groups, types and enrollment."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import Field

from app.assistant.tools.base import (
    PAGE_SIZE,
    NoArgs,
    Tool,
    ToolArgs,
    ToolContext,
    find_device,
    find_group,
    find_type,
    pick,
)
from app.devices.history import FleetOnlineResponse, device_availability, fleet_online_history
from app.devices.telemetry import TelemetryRange, get_device_telemetry
from app.rules.schemas import LiveCondition, LiveQuery

_GROUP = "Device group: name or id"
_TYPE = "Device type: name or id"
_DEVICE = "Device: name or id"
_MAX_BREAKDOWN = 20


class DeviceArgs(ToolArgs):
    device: str = Field(max_length=200, description=_DEVICE)


class DeviceRangeArgs(DeviceArgs):
    range: TelemetryRange = Field(default="24h", description="How far back. Default 24h")


class RangeArgs(ToolArgs):
    range: TelemetryRange = Field(default="24h", description="How far back. Default 24h")


class ListDevicesArgs(ToolArgs):
    search: str | None = Field(default=None, max_length=200, description="Part of a name, hostname or serial number")
    status: Literal["online", "offline", "never_seen"] | None = None
    group: str | None = Field(default=None, max_length=200, description=_GROUP)
    type: str | None = Field(default=None, max_length=200, description=_TYPE)
    architecture: str | None = Field(default=None, max_length=64, description="For example arm64")
    enabled: bool | None = None
    sort: Literal["name", "last_seen_at", "created_at"] = "name"
    descending: bool = False
    page: int = Field(default=1, ge=1, le=10_000)


class MetricDevicesArgs(ToolArgs):
    conditions: list[LiveCondition] = Field(
        default_factory=list, max_length=10, description="Each compares one metric field with a number"
    )
    match: Literal["all", "any"] = "all"
    state: Literal["any", "online", "offline"] = "any"
    alerts: Literal["any", "active", "none"] = "any"
    group: str | None = Field(default=None, max_length=200, description=_GROUP)
    type: str | None = Field(default=None, max_length=200, description=_TYPE)
    fresh_minutes: int = Field(default=5, ge=1, le=10_080, description="Ignore readings older than this")


class SearchArgs(ToolArgs):
    search: str = Field(default="", max_length=200)


class EnrollmentArgs(ToolArgs):
    status: Literal["pending", "approved", "rejected", "claimed", "expired"] | None = None


def _names(ctx: ToolContext) -> tuple[dict[Any, str], dict[Any, str]]:
    """(group names, type names) by id. Empty for a role that may not list them."""
    allowed = ctx.permissions
    fleet = ctx.services.fleet
    groups = fleet.list_device_groups(**ctx.who) if "device_group.read" in allowed else []
    types = fleet.list_device_types(**ctx.who) if "device_type.read" in allowed else []
    return {group.id: group.name for group in groups}, {item.id: item.name for item in types}


def _filters(ctx: ToolContext, args: ListDevicesArgs | MetricDevicesArgs) -> tuple[Any, Any]:
    return (
        find_group(ctx, args.group).id if args.group else None,
        find_type(ctx, args.type).id if args.type else None,
    )


def fleet_summary(ctx: ToolContext, _args: NoArgs) -> dict[str, Any]:
    fleet = ctx.services.fleet

    def count(**filters: Any) -> int:
        return fleet.list_devices(**ctx.who, page_size=1, **filters).total

    out: dict[str, Any] = {
        "devices": count(),
        "online": count(status="online"),
        "offline": count(status="offline"),
        "never_seen": count(status="never_seen"),
        "disabled": count(enabled=False),
    }
    allowed = ctx.permissions
    if "device_group.read" in allowed:
        groups = fleet.list_device_groups(**ctx.who)
        out["group_count"] = len(groups)
        out["groups"] = [
            {
                "name": group.name,
                "devices": count(device_group_id=group.id),
                "online": count(device_group_id=group.id, status="online"),
            }
            for group in groups[:_MAX_BREAKDOWN]
        ]
    if "device_type.read" in allowed:
        types = fleet.list_device_types(**ctx.who)
        used = sorted((item for item in types if item.device_count), key=lambda item: -item.device_count)
        # Counted here, not from device_count: a member limited to some groups sees only those devices.
        out["types"] = [{"name": item.name, "devices": count(device_type_id=item.id)} for item in used[:_MAX_BREAKDOWN]]
    return out


def _device_row(device: Any, groups: dict[Any, str], types: dict[Any, str]) -> dict[str, Any]:
    return {
        **pick(
            device,
            "id",
            "name",
            "public_id",
            "status",
            "last_seen_at",
            "is_enabled",
            "architecture",
            "hardware_model",
            "agent_version",
        ),
        "group": groups.get(device.device_group_id),
        "type": types.get(device.device_type_id),
    }


def list_devices(ctx: ToolContext, args: ListDevicesArgs) -> dict[str, Any]:
    group_id, type_id = _filters(ctx, args)
    page = ctx.services.fleet.list_devices(
        **ctx.who,
        search=args.search or None,
        status=args.status,
        device_group_id=group_id,
        device_type_id=type_id,
        architecture=args.architecture or None,
        enabled=args.enabled,
        sort=args.sort,
        order="desc" if args.descending else "asc",
        page=args.page,
        page_size=PAGE_SIZE,
    )
    groups, types = _names(ctx)
    return {
        "total": page.total,
        "page": args.page,
        "pages": -(-page.total // PAGE_SIZE),
        "devices": [_device_row(device, groups, types) for device in page.items],
    }


def find_devices_by_metrics(ctx: ToolContext, args: MetricDevicesArgs) -> dict[str, Any]:
    group_id, type_id = _filters(ctx, args)
    result = ctx.services.rules.live_devices(
        **ctx.who,
        query=LiveQuery(
            conditions=args.conditions,
            match=args.match,
            state=args.state,
            alerts=args.alerts,
            group_id=group_id,
            device_type_id=type_id,
            fresh_minutes=args.fresh_minutes,
            limit=PAGE_SIZE,
        ),
    )
    asked = {condition.field for condition in args.conditions}
    return {
        "matching": result.matching,
        "devices_checked": result.total,
        "devices": [
            {
                **pick(device, "id", "name", "online", "metrics_at"),
                "metrics": {
                    field: value
                    for field, value in device.metrics.items()
                    if field in (asked or {"cpu_percent", "memory_percent", "disk_percent", "temperature_c"})
                },
                "alerts": [f"{alert.rule_name} ({alert.severity}, {alert.status})" for alert in device.alerts[:5]],
            }
            for device in result.devices
        ],
    }


def list_metrics(ctx: ToolContext, args: SearchArgs) -> dict[str, Any]:
    metrics = ctx.services.rules.list_metrics(**ctx.who, search=args.search)
    return {
        "total": len(metrics),
        "metrics": [
            pick(metric, "field", "label", "unit", "description", "devices", "min", "max") for metric in metrics[:60]
        ],
    }


def get_device(ctx: ToolContext, args: DeviceArgs) -> dict[str, Any]:
    device = find_device(ctx, args.device)
    groups, types = _names(ctx)
    return {
        **_device_row(device, groups, types),
        **pick(
            device,
            "serial_number",
            "hostname",
            "local_ip",
            "os_name",
            "os_version",
            "kernel_version",
            "cpu_model",
            "cpu_cores",
            "memory_mb",
            "labels",
            "registered_at",
        ),
        "readings_at": device.mqtt_metrics_at,
        "readings": {
            key: value
            for key, value in list((device.mqtt_metrics or {}).items())[:80]
            if isinstance(value, int | float | str)
        },
    }


def device_telemetry(ctx: ToolContext, args: DeviceRangeArgs) -> dict[str, Any]:
    device = find_device(ctx, args.device)
    data = get_device_telemetry(
        ctx.services.data_plane,
        organization_id=ctx.organization_id,
        device_id=device.id,
        range_=args.range,
        now=ctx.now,
    )
    series = []
    for item in data.series:
        if not item.points:
            continue
        samples = sum(point.count for point in item.points)
        peak = max(item.points, key=lambda point: point.max)
        series.append(
            {
                "metric": item.name,
                "avg": round(sum(point.avg * point.count for point in item.points) / max(samples, 1), 2),
                "min": round(min(point.min for point in item.points), 2),
                "max": round(peak.max, 2),
                "max_around": peak.t,
                "last": round(item.points[-1].avg, 2),
            }
        )
    return {"device": device.name, "range": args.range, "start": data.start, "end": data.end, "series": series}


def get_device_availability(ctx: ToolContext, args: DeviceRangeArgs) -> dict[str, Any]:
    device = find_device(ctx, args.device)
    data = device_availability(
        ctx.services.data_plane,
        organization_id=ctx.organization_id,
        device_id=device.id,
        range_=args.range,
        now=ctx.now,
        live_status=device.status,
        last_seen_at=device.last_seen_at,
    )
    return {
        "device": device.name,
        **pick(data, "range", "uptime_percent", "offline_count"),
        "changes": [pick(change, "t", "status") for change in data.changes[-PAGE_SIZE:]],
    }


def online_history(ctx: ToolContext, args: RangeArgs) -> dict[str, Any]:
    total, online = ctx.services.fleet.fleet_counts(**ctx.who)
    data = fleet_online_history(
        ctx.services.data_plane,
        organization_id=ctx.organization_id,
        range_=args.range,
        total_devices=total,
        online_now=online,
        now=ctx.now,
    )
    points = _with_empty_buckets(data)
    lowest = min(points, key=lambda point: point[1], default=None)
    # About 24 points are enough to describe a curve. Each is the lowest of its part, so no outage is lost.
    step = max(1, len(points) // 24)
    parts = [points[index : index + step] for index in range(0, len(points), step)]
    return {
        **pick(data, "range", "total_devices", "online_now"),
        "lowest": lowest[1] if lowest else None,
        "lowest_at": lowest[0] if lowest else None,
        "highest": max((devices for _, devices in points), default=None),
        "online": [{"t": t, "devices": devices} for t, devices in (min(p, key=lambda point: point[1]) for p in parts)],
    }


def _with_empty_buckets(data: FleetOnlineResponse) -> list[tuple[datetime, int]]:
    """The data plane leaves out buckets in which no device reported: those are the outages."""
    seen = {int(bucket.t.timestamp()): bucket.devices for bucket in data.buckets}
    step = data.bucket_seconds
    if step <= 0:
        return [(bucket.t, bucket.devices) for bucket in data.buckets]
    start, end = data.start.timestamp(), data.end.timestamp()
    return [
        (datetime.fromtimestamp(at, UTC), seen.get(at, 0))
        for at in range(int(start // step) * step, int(end) + 1, step)
        # Silence in a bucket only partly inside the range means nothing.
        if at in seen or (at >= start and at + step <= end)
    ]


def list_device_software(ctx: ToolContext, args: DeviceArgs) -> dict[str, Any]:
    device = find_device(ctx, args.device)
    rows = ctx.services.software.list_for_device_operator(**ctx.who, device_id=device.id)
    return {
        "device": device.name,
        "total": len(rows),
        "software": [
            {
                **pick(
                    row,
                    "workload_key",
                    "kind",
                    "installed_version",
                    "health",
                    "sync_status",
                    "stopped_by_user",
                    "last_error",
                    "reported_at",
                ),
                "wanted_version": row.desired.version if row.desired else None,
                "newer_version": row.newer.version if row.newer else None,
            }
            for row in rows[:PAGE_SIZE]
        ],
    }


def list_device_actions(ctx: ToolContext, args: DeviceArgs) -> dict[str, Any]:
    device = find_device(ctx, args.device)
    actions = ctx.services.device_actions.list_actions(**ctx.who, device_id=device.id).actions
    return {
        "device": device.name,
        # SSH users, their passwords and command output stay out of the chat.
        "actions": [
            pick(action, "kind", "state", "module", "from_version", "last_error", "created_at", "reported_at")
            for action in actions
            if action.username is None
        ],
    }


def list_device_types(ctx: ToolContext, _args: NoArgs) -> dict[str, Any]:
    types = ctx.services.fleet.list_device_types(**ctx.who)
    fields = ["id", "name", "family", "architecture", "description"]
    if ctx.sees_all_devices:
        fields.append("device_count")  # counts the whole organization
    return {
        "total": len(types),
        "types": [pick(item, *fields) for item in sorted(types, key=lambda item: -item.device_count)[:50]],
    }


def list_device_groups(ctx: ToolContext, _args: NoArgs) -> dict[str, Any]:
    groups = ctx.services.fleet.list_device_groups(**ctx.who)
    return {
        "total": len(groups),
        "groups": [pick(group, "id", "name", "description", "labels", "device_count") for group in groups[:50]],
    }


def list_registration_tokens(ctx: ToolContext, _args: NoArgs) -> dict[str, Any]:
    tokens = ctx.services.fleet.list_registration_tokens(**ctx.who)
    return {
        "total": len(tokens),
        "tokens": [
            pick(token, "id", "name", "expires_at", "max_uses", "use_count", "revoked_at", "created_at")
            for token in tokens[:PAGE_SIZE]
        ],
    }


def list_enrollment_requests(ctx: ToolContext, args: EnrollmentArgs) -> dict[str, Any]:
    requests = ctx.services.fleet.list_enrollment_requests(**ctx.who, status=args.status)
    return {
        "total": len(requests),
        "requests": [
            pick(
                request,
                "id",
                "status",
                "requested_name",
                "suggested_name",
                "assigned_name",
                "hostname",
                "serial_number",
                "hardware_model",
                "architecture",
                "rejection_reason",
                "auto_approved",
                "created_at",
                "expires_at",
            )
            for request in requests[:PAGE_SIZE]
        ],
    }


TOOLS = [
    Tool(
        "fleet_summary",
        "How many devices there are: total, online, offline, never seen, per group and per type.",
        NoArgs,
        fleet_summary,
        "device.read",
    ),
    Tool(
        "list_devices",
        f"List devices, filtered and sorted, {PAGE_SIZE} per page, with the total. Not for metric values.",
        ListDevicesArgs,
        list_devices,
        "device.read",
    ),
    Tool(
        "find_devices_by_metrics",
        "Devices whose latest readings meet conditions, such as cpu_percent gt 80. Use list_metrics for other "
        "field names. For devices that have active alerts, leave conditions empty and set alerts to active.",
        MetricDevicesArgs,
        find_devices_by_metrics,
        "device.read",
    ),
    Tool(
        "list_metrics",
        "The metric fields devices report, with units and the current lowest and highest value.",
        SearchArgs,
        list_metrics,
        "device.read",
    ),
    Tool("get_device", "One device: status, hardware, OS, labels, readings.", DeviceArgs, get_device, "device.read"),
    Tool(
        "get_device_telemetry",
        "A device's metrics over time: average, lowest, highest and last value of each.",
        DeviceRangeArgs,
        device_telemetry,
        "device.read",
    ),
    Tool(
        "get_device_availability",
        "When a device was online and offline, and its uptime percentage.",
        DeviceRangeArgs,
        get_device_availability,
        "device.read",
    ),
    Tool(
        "fleet_online_history",
        "How many devices were online over time, for the whole organization.",
        RangeArgs,
        online_history,
        "device.read",
    ),
    Tool(
        "list_device_software",
        "Apps and packages on a device: installed and wanted version, health, last error.",
        DeviceArgs,
        list_device_software,
        "device.read",
    ),
    Tool(
        "list_device_actions",
        "Recent reboots, shutdowns, agent updates and repairs of a device.",
        DeviceArgs,
        list_device_actions,
        "device.reboot",
    ),
    Tool("list_device_types", "Device types.", NoArgs, list_device_types, "device_type.read"),
    Tool("list_device_groups", "Device groups.", NoArgs, list_device_groups, "device_group.read"),
    Tool(
        "list_registration_tokens",
        "Registration tokens: name, uses, expiry. Never the token itself.",
        NoArgs,
        list_registration_tokens,
        "device.read",
    ),
    Tool(
        "list_enrollment_requests",
        "Devices that asked to join and wait for approval, or were approved or rejected.",
        EnrollmentArgs,
        list_enrollment_requests,
        "device.read",
    ),
]
