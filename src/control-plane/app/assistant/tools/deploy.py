"""Write tool: install an artifact version on devices."""

from __future__ import annotations

import hashlib
import json
import uuid
from typing import Any

from pydantic import Field

from app.assistant.tools.base import (
    Done,
    Proposal,
    ToolArgs,
    ToolContext,
    WriteTool,
    as_uuid,
    choose,
    find_device,
    find_group,
    find_type,
)
from app.assistant.tools.operate import REBOOTS, some
from app.core.exceptions import ConflictError, ValidationAppError
from app.deployments.schemas import DeploymentCreate, DeploymentPreview, DeployTarget

# From here on, all devices at once is a risk worth a red card.
_MANY = 10


class CreateDeploymentArgs(ToolArgs):
    artifact: str = Field(max_length=255, description="Name from list_artifacts, or the id of one version")
    version: str | None = Field(default=None, max_length=100, description="Leave out for the newest upload")
    devices: list[str] = Field(default_factory=list, max_length=25, description="Devices: names or ids")
    device_groups: list[str] = Field(default_factory=list, max_length=10, description="All devices of these groups")
    device_types: list[str] = Field(default_factory=list, max_length=10, description="All devices of these types")
    batch_size: int | None = Field(default=None, ge=1, le=10_000, description="Start this many devices at a time")
    percent_steps: list[int] | None = Field(
        default=None,
        min_length=1,
        max_length=10,
        description="Or start with a share of the devices and grow, such as [10, 50, 100]",
    )
    wait_minutes: int | None = Field(default=None, ge=0, le=1440, description="Wait between batches or steps")
    pause_at_failed_percent: int | None = Field(
        default=None, ge=0, le=100, description="With percent_steps: pause when more than this share of devices failed"
    )
    name: str | None = Field(default=None, max_length=255)


def _find_version(ctx: ToolContext, wanted: str, version: str | None) -> Any:
    artifacts = ctx.services.artifacts
    if artifact_id := as_uuid(wanted):
        found = artifacts.get_artifact(**ctx.who, artifact_id=artifact_id)
        if version and version.casefold() != found.version.casefold():
            raise ValidationAppError("version_mismatch", f"This id is version {found.version} of {found.name}.")
        return found
    packages = (
        artifacts.list_packages(**ctx.who, name=wanted, page_size=10).items
        or artifacts.list_packages(**ctx.who, search=wanted, page_size=100).items
    )
    package = choose("artifact", wanted, packages, lambda p: (p.latest.id, p.name), "See list_artifacts.")
    if not version:
        return package.latest
    same = {"name": package.name, "kind": package.kind}
    versions = (
        artifacts.list_artifacts(**ctx.who, **same, version=version, version_exact=True, page_size=10).items
        or artifacts.list_artifacts(**ctx.who, **same, page_size=100).items
    )
    newest = ", ".join(item.version for item in versions[:10])
    return choose(
        f"version of {package.name}", version, versions, lambda v: (v.id, v.version), f"The newest are: {newest}."
    )


def _rollout(args: CreateDeploymentArgs) -> dict[str, Any]:
    if args.batch_size and args.percent_steps:
        raise ValidationAppError("invalid_rollout", "Choose batch_size or percent_steps, not both.")
    if args.pause_at_failed_percent is not None and not args.percent_steps:
        raise ValidationAppError("invalid_rollout", "Pausing after failures needs percent_steps.")
    if args.wait_minutes and not (args.batch_size or args.percent_steps):
        raise ValidationAppError("invalid_rollout", "wait_minutes needs batch_size or percent_steps.")
    delay = (args.wait_minutes or 0) * 60
    if args.batch_size:
        return {"strategy": "batched", "batch_size": args.batch_size, "delay_seconds": delay}
    if args.percent_steps:
        first, *rest = args.percent_steps
        return {
            "strategy": "phased",
            "phases": [{"percent": first}, *({"percent": step, "delay_seconds": delay} for step in rest)],
            "failure_threshold_percent": args.pause_at_failed_percent,
        }
    return {"strategy": "immediate"}


def _rollout_text(args: CreateDeploymentArgs) -> str:
    wait = f", {args.wait_minutes} minutes apart" if args.wait_minutes else ""
    if args.batch_size:
        return f"{args.batch_size} at a time{wait}. It goes on when devices fail."
    if args.percent_steps:
        steps = " → ".join(f"{step}%" for step in args.percent_steps)
        limit = args.pause_at_failed_percent
        failures = "It goes on when devices fail." if limit is None else f"It pauses when more than {limit}% failed."
        return f"{steps} of the devices{wait}. {failures}"
    return "All at once"


def _prepare(ctx: ToolContext, request: dict[str, Any]) -> tuple[DeploymentCreate, DeploymentPreview, Any]:
    """The Deploy for ``request``, with the settings its devices already have, and what it would do."""
    service = ctx.services.deployments
    in_use = service.settings_in_use(
        **ctx.who, artifact_id=uuid.UUID(request["artifact_id"]), target=DeployTarget(**request["target"])
    )
    if len(in_use) > 1:
        # One Deploy has one set of settings: some devices would lose theirs.
        lines = "; ".join(
            f"{some([device.name for device in devices])}: "
            + ("own settings" if source else "the artifact's defaults, or not installed")
            for source, devices in in_use
        )
        raise ConflictError(
            "settings_differ",
            f"These devices need separate deployments, because their settings for it differ. {lines}.",
        )
    source = in_use[0][0]
    payload = DeploymentCreate(
        **request,
        overrides=source.overrides or {} if source else {},
        secrets_from_deployment_id=source.id if source else None,
    )
    return payload, service.preview_deployment(**ctx.who, payload=payload), source


def _fingerprint(preview: DeploymentPreview) -> str:
    """Changes when the Deploy would do something else than the card said."""
    devices = sorted(
        (str(item.device_id), item.action, str(item.current and item.current.deployment_id)) for item in preview.devices
    )
    return hashlib.sha256(json.dumps([preview.spec, devices], sort_keys=True, default=str).encode()).hexdigest()


def _grouped(rows: list[tuple[str, str]]) -> list[str]:
    """Lines of "what: devices" for (what, device name) pairs."""
    groups: dict[str, list[str]] = {}
    for what, name in rows:
        groups.setdefault(what, []).append(name)
    return [f"{what}: {some(names)}" for what, names in groups.items()]


def create_deployment(ctx: ToolContext, args: CreateDeploymentArgs) -> Proposal:
    ctx.require_role("deployment.create")
    artifact = _find_version(ctx, args.artifact, args.version)
    devices = [find_device(ctx, name) for name in args.devices]
    groups = [find_group(ctx, name) for name in args.device_groups]
    types = [find_type(ctx, name) for name in args.device_types]
    if not devices and not groups and not types:
        raise ValidationAppError("no_target", "Say which devices, device groups or device types get it.")
    request = {
        "artifact_id": str(artifact.id),
        "target": {
            "device_ids": [str(item.id) for item in devices],
            "group_ids": [str(item.id) for item in groups],
            "device_type_ids": [str(item.id) for item in types],
        },
        "rollout": _rollout(args),
        "name": args.name,
    }
    payload, preview, source = _prepare(ctx, request)
    installs = [item for item in preview.devices if item.action == "install"]
    skipped = [(item.reason or "skipped", item.device_name) for item in preview.devices if item.action == "skip"]
    skipped += [("The device is disabled.", item.name) for item in devices if not item.is_enabled]
    if not installs:
        raise ConflictError("nothing_to_deploy", f"No device would get it. {' '.join(_grouped(skipped))}")
    replaces = [
        (f"{item.current.name} {item.current.version}" if item.current else "Nothing yet", item.device_name)
        for item in installs
    ]
    chosen = [f"group {item.name}" for item in groups] + [f"type {item.name}" for item in types]
    reboots = preview.kind == "os_update"
    fields: list[tuple[str, str | list[str]]] = [("Software", f"{preview.artifact.name} {preview.artifact.version}")]
    if args.name:
        fields.append(("Deployment name", args.name))
    if chosen:
        fields.append(("Chosen by", f"{', '.join(chosen)} (enabled devices only)"))
    fields += [("Installs on, and replaces", _grouped(replaces)), ("Rollout", _rollout_text(args))]
    if skipped:
        fields.append(("Left out", _grouped(skipped)))
    if source:
        # Names only: values may be private, and this is stored with the chat.
        names = sorted(payload.overrides) + [f"secret {name}" for name in preview.spec.get("secret_env") or []]
        fields.append(("Keeps the settings the devices have now", ", ".join(names)))
    if reboots:
        fields.append(("Effect", REBOOTS))
    return Proposal(
        title=f"Deploy {preview.artifact.name} {preview.artifact.version} to "
        f"{len(installs)} device{'' if len(installs) == 1 else 's'}",
        fields=fields,
        arguments={"request": request, "fingerprint": _fingerprint(preview)},
        danger=reboots or (len(installs) >= _MANY and payload.rollout.strategy == "immediate"),
    )


def apply_create_deployment(ctx: ToolContext, stored: dict[str, Any]) -> Done:
    payload, preview, _ = _prepare(ctx, stored["request"])
    if _fingerprint(preview) != stored["fingerprint"]:
        raise ConflictError("deployment_changed", "The devices or their software changed since. Ask again.")
    deployment = ctx.services.deployments.create_deployment(**ctx.who, payload=payload)
    note = "Devices install it when they are in contact. Its page shows the progress."
    return Done(
        {"deployment_id": deployment.id, "status": deployment.status, "note": note},
        path=f"/deployments/{deployment.id}",
        note=note,
    )


TOOLS = [
    WriteTool(
        "create_deployment",
        "Propose to install an artifact version on devices, or to update them to it. Devices that run it with "
        "their own settings keep them. For many devices, suggest percent_steps with pause_at_failed_percent.",
        CreateDeploymentArgs,
        create_deployment,
        "deployment.create",
        apply=apply_create_deployment,
    ),
]
