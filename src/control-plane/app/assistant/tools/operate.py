"""Write tools: orders to devices, control of deployments, and deleting."""

from __future__ import annotations

import uuid
from typing import Any, Literal

from pydantic import Field

from app.assistant.tools.alerting import which_rule
from app.assistant.tools.base import (
    Done,
    Proposal,
    ToolArgs,
    ToolContext,
    WriteTool,
    choose,
    find_device,
    find_group,
    find_rule,
    find_team,
)
from app.assistant.tools.devices import which_device
from app.core.exceptions import ConflictError, ValidationAppError
from app.device_actions.schemas import RestartModuleRequest, SoftwareActionRequest

_DEVICE = "Device: name or id"


class DeviceArgs(ToolArgs):
    device: str = Field(max_length=200, description=_DEVICE)


class PowerArgs(DeviceArgs):
    action: Literal["reboot", "shutdown"]


class ModuleArgs(DeviceArgs):
    module: str = Field(max_length=64, description="Name of the agent module, such as heartbeat")


class SoftwareArgs(DeviceArgs):
    software: str = Field(max_length=255, description="workload_key from list_device_software")
    action: Literal["restart", "stop", "start"]
    service: str | None = Field(
        default=None, max_length=128, description="One service of a compose app. Leave out for the whole app"
    )


class DeploymentActionArgs(ToolArgs):
    deployment_id: uuid.UUID = Field(description="From list_deployments")
    action: Literal["cancel", "pause", "resume", "retry_failed"]


class RollbackArgs(ToolArgs):
    deployment_id: uuid.UUID = Field(description="From list_deployments")


class DeleteArgs(ToolArgs):
    kind: Literal["rule", "device", "device_group", "team"]
    name: str = Field(max_length=200, description="Name or id")


# ---- orders to a device ------------------------------------------------------------------


def _state(ctx: ToolContext, device: Any) -> str:
    if device.status == "online":
        return "online"
    minutes = round(ctx.services.device_actions.settings.device_action_ttl_seconds / 60)
    return f"not online: the order is dropped if the device does not come back within {minutes} minutes"


def _ordered(device_id: uuid.UUID, order: str) -> Done:
    note = "The order waits for the device, which reports the result on its page."
    return Done({"device_id": device_id, "ordered": order, "note": note}, path=f"/devices/{device_id}", note=note)


def device_power(ctx: ToolContext, args: PowerArgs) -> Proposal:
    device = find_device(ctx, args.device)
    ctx.require("device.reboot", device.device_group_id)
    reboot = args.action == "reboot"
    effect = (
        "It restarts and is offline for a short time. Everything on it stops meanwhile."
        if reboot
        else "It goes off. Someone has to power it on again at the site."
    )
    return Proposal(
        title=f"{'Reboot' if reboot else 'Shut down'} device “{device.name}”",
        fields=[("Device", which_device(device)), ("State", _state(ctx, device)), ("Effect", effect)],
        arguments={"device_id": str(device.id), "action": args.action},
        danger=True,
    )


def apply_device_power(ctx: ToolContext, stored: dict[str, Any]) -> Done:
    actions, device_id = ctx.services.device_actions, uuid.UUID(stored["device_id"])
    order = actions.reboot if stored["action"] == "reboot" else actions.shutdown
    order(**ctx.who, device_id=device_id)
    return _ordered(device_id, stored["action"])


def update_device_agent(ctx: ToolContext, args: DeviceArgs) -> Proposal:
    device = find_device(ctx, args.device)
    ctx.require("device.update_agent", device.device_group_id)
    if not device.agent_version:
        raise ValidationAppError("agent_version_unknown", "This device has not reported a meteorcli version yet.")
    return Proposal(
        title=f"Update meteorcli on “{device.name}”",
        fields=[
            ("Device", which_device(device)),
            ("State", _state(ctx, device)),
            ("Version", f"{device.agent_version} → the latest"),
            ("Effect", "The agent service restarts briefly."),
        ],
        arguments={"device_id": str(device.id)},
        danger=True,
    )


def apply_update_device_agent(ctx: ToolContext, stored: dict[str, Any]) -> Done:
    device_id = uuid.UUID(stored["device_id"])
    ctx.services.device_actions.update_agent(**ctx.who, device_id=device_id)
    return _ordered(device_id, "update_agent")


def restart_agent_module(ctx: ToolContext, args: ModuleArgs) -> Proposal:
    device = find_device(ctx, args.device)
    ctx.require("device.update_agent", device.device_group_id)
    return Proposal(
        title=f"Restart agent module “{args.module}” on “{device.name}”",
        fields=[("Device", which_device(device)), ("State", _state(ctx, device))],
        arguments={"device_id": str(device.id), "module": RestartModuleRequest(module=args.module).module},
    )


def apply_restart_agent_module(ctx: ToolContext, stored: dict[str, Any]) -> Done:
    device_id = uuid.UUID(stored["device_id"])
    ctx.services.device_actions.restart_module(
        **ctx.who, device_id=device_id, payload=RestartModuleRequest(module=stored["module"])
    )
    return _ordered(device_id, "restart_module")


def run_device_diagnostics(ctx: ToolContext, args: DeviceArgs) -> Proposal:
    device = find_device(ctx, args.device)
    ctx.require("device.update_agent", device.device_group_id)
    return Proposal(
        title=f"Run diagnostics on “{device.name}”",
        fields=[
            ("Device", which_device(device)),
            ("State", _state(ctx, device)),
            ("Effect", "The agent checks itself and reports. Nothing on the device changes."),
        ],
        arguments={"device_id": str(device.id)},
    )


def apply_run_device_diagnostics(ctx: ToolContext, stored: dict[str, Any]) -> Done:
    device_id = uuid.UUID(stored["device_id"])
    ctx.services.device_actions.run_diagnostics(**ctx.who, device_id=device_id)
    return _ordered(device_id, "run_diagnostics")


def control_software(ctx: ToolContext, args: SoftwareArgs) -> Proposal:
    device = find_device(ctx, args.device)
    ctx.require("software.manage", device.device_group_id)
    rows = ctx.services.software.list_for_device_operator(**ctx.who, device_id=device.id)
    software = choose(
        "software on this device", args.software, rows, lambda r: (r.id, r.workload_key), "See list_device_software."
    )
    if args.service and software.kind != "docker_compose":
        raise ValidationAppError("service_not_allowed", "Only a compose app has services to choose from.")
    order = SoftwareActionRequest(kind=f"workload_{args.action}", service=args.service)
    effect = {
        "restart": "It stops and starts again.",
        "stop": "It stays off, also after a reboot, until someone starts it.",
        "start": "It runs again.",
    }[args.action]
    return Proposal(
        title=f"{args.action.capitalize()} “{software.workload_key}” on “{device.name}”",
        fields=[
            ("Device", which_device(device)),
            ("State", _state(ctx, device)),
            *([("Only service", args.service)] if args.service else []),
            ("Effect", effect),
        ],
        arguments={
            "device_id": str(device.id),
            "software_id": str(software.id),
            "kind": order.kind,
            "service": order.service,
        },
        danger=args.action == "stop",
    )


def apply_control_software(ctx: ToolContext, stored: dict[str, Any]) -> Done:
    device_id = uuid.UUID(stored["device_id"])
    ctx.services.device_actions.order_software_action(
        **ctx.who,
        device_id=device_id,
        software_id=uuid.UUID(stored["software_id"]),
        payload=SoftwareActionRequest(kind=stored["kind"], service=stored["service"]),
    )
    return _ordered(device_id, stored["kind"])


# ---- deployments ---------------------------------------------------------------------------

_COUNTS = ("succeeded", "failed", "updating", "queued", "pending", "timed_out", "cancelled", "skipped")


def _deployment(deployment: Any) -> list[tuple[str, str]]:
    artifact = deployment.artifact
    counts = deployment.counts.model_dump()
    devices = ", ".join(f"{counts[key]} {key.replace('_', ' ')}" for key in _COUNTS if counts.get(key))
    return [
        ("Software", f"{artifact.name} {artifact.version}" if artifact else deployment.workload_key),
        ("Started", f"{deployment.created_at:%Y-%m-%d %H:%M} UTC"),
        ("Devices", devices or "none"),
    ]


# An OS update installs the other system and starts it.
REBOOTS = "Each device reboots."


def _name(deployment: Any) -> str:
    return deployment.name or str(deployment.id)[:8]


def control_deployment(ctx: ToolContext, args: DeploymentActionArgs) -> Proposal:
    ctx.require("deployment.cancel" if args.action in ("cancel", "pause") else "deployment.create")
    deployment = ctx.services.deployments.get_deployment(**ctx.who, deployment_id=args.deployment_id)
    failed = sum(device.status == "failed" for device in deployment.devices or [])
    problem = {
        "cancel": deployment.status not in ("in_progress", "paused")
        and "Only a running or paused one can be cancelled.",
        "pause": (deployment.status != "in_progress" or deployment.rollout.get("strategy") not in ("batched", "phased"))
        and "Only a running deployment in batches or phases can be paused.",
        "resume": deployment.status != "paused" and "It is not paused.",
        "retry_failed": not failed and "It has no failed devices.",
    }[args.action]
    if problem:
        raise ConflictError("not_possible", f"{problem} It is {deployment.status.replace('_', ' ')}.")
    if args.action in ("resume", "retry_failed") and deployment.rolled_back:
        raise ConflictError("deployment_rolled_back", "This deployment was rolled back.")
    title, effect = {
        "cancel": (
            "Cancel",
            "Devices that have not finished go back to what they had. Finished ones keep the new one.",
        ),
        "pause": ("Pause", "No further devices start. Those that already started finish."),
        "resume": ("Resume", "The next devices start as planned. With too many failures it pauses again at once."),
        "retry_failed": ("Retry the failed devices of", f"{failed} failed now. They try again."),
    }[args.action]
    reboots = args.action == "retry_failed" and deployment.kind == "os_update"
    if reboots:
        effect += f" {REBOOTS}"
    return Proposal(
        title=f"{title} deployment “{_name(deployment)}”",
        fields=[*_deployment(deployment), ("Effect", effect)],
        arguments={"deployment_id": str(deployment.id), "action": args.action},
        danger=args.action == "cancel" or reboots,
    )


def apply_control_deployment(ctx: ToolContext, stored: dict[str, Any]) -> Done:
    service = ctx.services.deployments
    run = {
        "cancel": service.cancel_deployment,
        "pause": service.pause_deployment,
        "resume": service.resume_deployment,
        "retry_failed": service.retry_failed,
    }[stored["action"]]
    deployment = run(**ctx.who, deployment_id=uuid.UUID(stored["deployment_id"]))
    note = None
    if stored["action"] == "resume" and deployment.status == "paused":
        note = "It paused again at once: too many devices have failed."
    return Done(
        {"deployment_id": deployment.id, "status": deployment.status, "note": note},
        path=f"/deployments/{deployment.id}",
        note=note,
    )


def _targets(preview: Any) -> dict[str, list[str]]:
    return {str(group.previous_deployment_id): sorted(map(str, group.device_ids)) for group in preview.groups}


def rollback_deployment(ctx: ToolContext, args: RollbackArgs) -> Proposal:
    ctx.require("deployment.rollback")
    deployment = ctx.services.deployments.get_deployment(**ctx.who, deployment_id=args.deployment_id)
    if deployment.rolled_back:
        # Again would take devices back that got something newer since.
        raise ConflictError("deployment_rolled_back", "This deployment was already rolled back.")
    preview = ctx.services.deployments.preview_rollback(**ctx.who, deployment_id=args.deployment_id)
    if preview.blocked_code:
        raise ConflictError(preview.blocked_code, preview.blocked_reason)
    effect = "The devices install the earlier version with its settings again, all at once."
    if deployment.kind == "os_update":
        effect += f" {REBOOTS}"
    lines = []
    for group in preview.groups:
        version = f"{group.artifact.name} {group.artifact.version}" if group.artifact else "an earlier version"
        lines.append(f"{version}: {some(group.device_names)}")
    return Proposal(
        title=f"Roll back deployment “{_name(deployment)}”",
        fields=[
            *_deployment(deployment),
            ("Goes back to", lines),
            *([("Stays as it is", some([d.device_name for d in preview.skipped]))] if preview.skipped else []),
            ("Effect", effect),
        ],
        arguments={"deployment_id": str(deployment.id), "targets": _targets(preview)},
        danger=True,
    )


def some(names: list[str], limit: int = 10) -> str:
    rest = f" and {len(names) - limit} more" if len(names) > limit else ""
    return f"{len(names)} device{'' if len(names) == 1 else 's'} ({', '.join(names[:limit])}{rest})"


def apply_rollback_deployment(ctx: ToolContext, stored: dict[str, Any]) -> Done:
    service, deployment_id = ctx.services.deployments, uuid.UUID(stored["deployment_id"])
    if _targets(service.preview_rollback(**ctx.who, deployment_id=deployment_id)) != stored["targets"]:
        raise ConflictError("rollback_changed", "The devices or their earlier versions changed since. Ask again.")
    done = service.rollback_deployment(**ctx.who, deployment_id=deployment_id)
    note = None
    # Disabled devices, and those that cannot run the earlier version, are left out without an error.
    reached = sum(item.counts.total - item.counts.skipped for item in done.deployments)
    missed = sum(len(ids) for ids in stored["targets"].values()) - reached
    if missed:
        why = done.failed[0].message if done.failed else "disabled, or not able to run the earlier version."
        note = f"{missed} device{'' if missed == 1 else 's'} not rolled back: {why}"
    return Done(
        {"deployments": [str(item.id) for item in done.deployments], "problems": note},
        path=f"/deployments/{done.deployments[0].id}",
        note=note,
    )


# ---- deleting ----------------------------------------------------------------------------------


def delete(ctx: ToolContext, args: DeleteArgs) -> Proposal:
    """One tool for all, but each kind needs its own permission."""
    ctx.require_role(f"{args.kind}.delete")
    if args.kind == "rule":
        item = find_rule(ctx, args.name)
        # A member of some device groups may only delete rules within them.
        ctx.services.rules.check_rule_change(**ctx.who, rule_id=item.id)
        fields = [*which_rule(ctx, item), ("Effect", "Its open alerts resolve. The history stays.")]
    elif args.kind == "device":
        item = find_device(ctx, args.name)
        ctx.require("device.delete", item.device_group_id)
        fields = [
            ("Device", which_device(item)),
            ("Effect", "It is removed with its history and can no longer connect. This cannot be undone."),
        ]
    elif args.kind == "device_group":
        item = find_group(ctx, args.name)
        ctx.services.fleet.check_delete_device_group(**ctx.who, group_id=item.id)
        fields = [("Effect", "It has no devices. Members limited to this group only will see no devices.")]
    else:
        item = find_team(ctx, args.name)
        fields = [("Effect", f"Its {item.member_count} members stay in the organization.")]
    return Proposal(
        title=f"Delete {args.kind.replace('_', ' ')} “{item.name}”",
        fields=fields,
        arguments={"kind": args.kind, "id": str(item.id)},
        danger=True,
    )


def apply_delete(ctx: ToolContext, stored: dict[str, Any]) -> Done:
    services, id_ = ctx.services, uuid.UUID(stored["id"])
    if stored["kind"] == "rule":
        services.rules.delete_rule(**ctx.who, rule_id=id_)
    elif stored["kind"] == "device":
        services.fleet.delete_device(**ctx.who, device_id=id_)
    elif stored["kind"] == "device_group":
        services.fleet.delete_device_group(**ctx.who, group_id=id_)
    else:
        services.teams.delete_team(**ctx.who, team_id=id_)
    return Done({"deleted": True})


TOOLS = [
    WriteTool(
        "device_power",
        "Propose to reboot a device or shut it down.",
        PowerArgs,
        device_power,
        "device.reboot",
        apply=apply_device_power,
    ),
    WriteTool(
        "update_device_agent",
        "Propose to update meteorcli, the MeteorCloud agent, on a device to the latest version.",
        DeviceArgs,
        update_device_agent,
        "device.update_agent",
        apply=apply_update_device_agent,
    ),
    WriteTool(
        "restart_agent_module",
        "Propose to restart one module of the agent on a device.",
        ModuleArgs,
        restart_agent_module,
        "device.update_agent",
        apply=apply_restart_agent_module,
    ),
    WriteTool(
        "run_device_diagnostics",
        "Propose to let the agent on a device check itself.",
        DeviceArgs,
        run_device_diagnostics,
        "device.update_agent",
        apply=apply_run_device_diagnostics,
    ),
    WriteTool(
        "control_software",
        "Propose to restart, stop or start an app on a device.",
        SoftwareArgs,
        control_software,
        "software.manage",
        apply=apply_control_software,
    ),
    WriteTool(
        "control_deployment",
        "Propose to cancel, pause or resume a deployment, or to retry its failed devices.",
        DeploymentActionArgs,
        control_deployment,
        "deployment.cancel",
        apply=apply_control_deployment,
    ),
    WriteTool(
        "rollback_deployment",
        "Propose to return the devices of a deployment to the version they had before it.",
        RollbackArgs,
        rollback_deployment,
        "deployment.rollback",
        apply=apply_rollback_deployment,
    ),
    WriteTool(
        "delete",
        "Propose to delete a rule, a device, an empty device group or a team.",
        DeleteArgs,
        delete,
        "rule.delete",
        apply=apply_delete,
    ),
]
