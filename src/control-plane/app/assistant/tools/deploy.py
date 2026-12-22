"""Write tool: install an artifact version on devices."""

from __future__ import annotations

import hashlib
import json
import uuid
from collections import Counter
from dataclasses import dataclass
from typing import Any

from pydantic import Field

from app.artifacts.models import ArtifactKind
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
from app.deployments.rollout import phase_sizes
from app.deployments.schemas import DeploymentCreate, DeploymentPreview, DeployRollout, DeployTarget
from app.deployments.service import SettingsInUse

# Starting this many devices at once is a risk worth a red card.
_MANY = 10


class CreateDeploymentArgs(ToolArgs):
    artifact: str = Field(max_length=255, description="Name from list_artifacts, or the id of one version")
    version: str | None = Field(default=None, max_length=100, description="Leave out for the newest that fits")
    kind: ArtifactKind | None = Field(default=None, description="Only when two artifacts have the same name")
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
        default=None, ge=0, le=100, description="With percent_steps: pause when this share of finished devices failed"
    )
    name: str | None = Field(default=None, max_length=255)


def _targets(ctx: ToolContext, target: DeployTarget) -> list[Any]:
    return ctx.services.deployments.expand_targets(
        membership=ctx.membership,
        organization_id=ctx.organization_id,
        device_ids=target.device_ids,
        group_ids=target.group_ids,
        device_type_ids=target.device_type_ids,
    )


def _able(ctx: ToolContext, kind: Any, devices: list[Any]) -> list[Any]:
    """Without the devices that are skipped anyway, because they cannot run this kind of software."""
    return [device for device in devices if ctx.services.deployments.device_supports_kind(device, kind.value)]


def _made_for(artifact: Any, device: Any) -> bool:
    return not artifact.device_type_ids or device.device_type_id in artifact.device_type_ids


def _find_version(ctx: ToolContext, args: CreateDeploymentArgs, devices: list[Any]) -> Any:
    """The version asked for, or the newest one that is made for all these devices."""
    artifacts, wanted, version = ctx.services.artifacts, args.artifact, args.version
    if artifact_id := as_uuid(wanted):
        package = artifacts.get_artifact(**ctx.who, artifact_id=artifact_id)
        if not version or version.casefold() == package.version.casefold():
            return package
    else:
        found = (
            artifacts.list_packages(**ctx.who, kind=args.kind, name=wanted, page_size=10).items
            or artifacts.list_packages(**ctx.who, kind=args.kind, search=wanted, page_size=100).items
        )
        package = choose(
            "artifact",
            wanted,
            found,
            lambda p: (p.latest.id, f"{p.name}, kind {p.kind.value}", p.name),
            "See list_artifacts.",
        )
    same = {"name": package.name, "kind": package.kind}
    if version:
        rows = artifacts.list_artifacts(**ctx.who, **same, version=version, version_exact=True, page_size=100).items
        rows = [row for row in rows if not row.tag_moved_at] or rows
        if len(rows) > 1:
            able = _able(ctx, package.kind, devices)
            rows = [row for row in rows if all(_made_for(row, device) for device in able)] or rows
        if len(rows) == 1:
            return rows[0]
    versions = rows if version and rows else artifacts.list_artifacts(**ctx.who, **same, page_size=100).items
    if version:
        newest = ", ".join(item.version for item in versions[:10])
        return choose(
            f"version of {package.name}",
            version,
            versions,
            # Several uploads of the same version: only their time tells them apart.
            lambda v: (v.id, f"{v.version} of {v.created_at:%Y-%m-%d %H:%M} UTC", v.version)
            if rows
            else (v.id, v.version),
            f"The newest are: {newest}.",
        )
    able = _able(ctx, package.kind, devices)
    for item in versions:
        # A tag that was pushed again: this is what it used to be.
        if not item.tag_moved_at and all(_made_for(item, device) for device in able):
            return item
    raise ConflictError(
        "no_version_for_all",
        f"No version of {package.name} is made for the device types of all these devices. Deploy to one device "
        "type at a time, or name a version.",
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
        if limit is None:
            failures = "It goes on when devices fail."
        elif limit == 0:
            failures = "It pauses on the first failure."
        else:
            failures = f"It pauses when {limit}% or more of the finished devices failed."
        return f"{steps} of the devices{wait}. {failures}"
    return "All at once"


@dataclass(frozen=True)
class _Prepared:
    payload: DeploymentCreate
    preview: DeploymentPreview
    in_use: list[SettingsInUse]


def _prepare(ctx: ToolContext, request: dict[str, Any], devices: list[Any]) -> _Prepared:
    """The Deploy for ``request``, with the settings its devices already have, and what it would do."""
    service = ctx.services.deployments
    artifact = ctx.services.artifacts.get_artifact(**ctx.who, artifact_id=uuid.UUID(request["artifact_id"]))
    names = {device.id: device.name for device in _able(ctx, artifact.kind, devices)}
    in_use = [
        item
        for item in service.settings_in_use(**ctx.who, artifact_id=artifact.id, devices=devices)
        if item.device_id in names
    ]
    twice = sorted(names[id_] for id_, count in Counter(item.device_id for item in in_use).items() if count > 1)
    if twice:
        raise ConflictError(
            "runs_more_than_once",
            f"{some(twice)} run {artifact.name} more than once. Say to use the Deployments page for this.",
        )
    # One Deploy has one set of settings: with several, some devices would lose theirs.
    groups: list[tuple[SettingsInUse | None, list[str]]] = []
    current = {item.device_id: item for item in in_use}
    for device_id, name in names.items():
        own = current.get(device_id)
        own = own if own and (own.overrides or own.secrets) else None
        for source, members in groups:
            if (source and (source.overrides, source.secrets)) == (own and (own.overrides, own.secrets)):
                members.append(name)
                break
        else:
            groups.append((own, [name]))
    if len(groups) > 1:
        lines = "; ".join(
            f"{some(members)}: " + ("own settings" if source else "the artifact's defaults, or not installed")
            for source, members in groups
        )
        raise ConflictError(
            "settings_differ",
            f"These devices need separate deployments, because their settings for it differ. {lines}.",
        )
    source = groups[0][0] if groups else None
    payload = DeploymentCreate(
        **request,
        overrides=source.overrides if source else {},
        secrets_from_deployment_id=source.deployment.id if source and source.secrets else None,
    )
    try:
        preview = service.preview_deployment(**ctx.who, payload=payload)
    except ValidationAppError as exc:
        if source and exc.code == "invalid_deploy_spec":
            # Its message quotes the settings, which the provider must not get.
            raise ConflictError(
                "settings_do_not_fit",
                "The settings the devices have now do not fit this version. Say to use the Deployments page.",
            ) from None
        raise
    return _Prepared(payload, preview, in_use)


def _fingerprint(prepared: _Prepared) -> str:
    """Changes when the Deploy would do something else than the card said."""
    preview = prepared.preview
    runs = sorted(f"{item.device_id} {item.deployment.id}" for item in prepared.in_use)
    devices = sorted(
        (str(item.device_id), item.action, str(item.current and item.current.deployment_id)) for item in preview.devices
    )
    return hashlib.sha256(json.dumps([preview.spec, devices, runs], sort_keys=True, default=str).encode()).hexdigest()


def _grouped(rows: list[tuple[str, str]]) -> list[str]:
    """Lines of "what: devices" for (what, device name) pairs."""
    groups: dict[str, list[str]] = {}
    for what, name in rows:
        groups.setdefault(what, []).append(name)
    return [f"{what}: {some(names)}" for what, names in groups.items()]


def _software(artifact: Any) -> str:
    # The digest tells images apart whose tag was pushed again.
    digest = f" ({artifact.image_digest[:19]})" if artifact.image_digest else ""
    return f"{artifact.name} {artifact.version}{digest}"


def _first(rollout: DeployRollout, total: int) -> int:
    """How many devices start at once."""
    if rollout.strategy == "batched":
        return min(rollout.batch_size or total, total)
    return phase_sizes(total, [phase.model_dump() for phase in rollout.phases])[0] if rollout.phases else total


def create_deployment(ctx: ToolContext, args: CreateDeploymentArgs) -> Proposal:
    ctx.require_role("deployment.create")
    devices = [find_device(ctx, name) for name in args.devices]
    groups = [find_group(ctx, name) for name in args.device_groups]
    types = [find_type(ctx, name) for name in args.device_types]
    if not devices and not groups and not types:
        raise ValidationAppError("no_target", "Say which devices, device groups or device types get it.")
    target = {
        "device_ids": [str(item.id) for item in devices],
        "group_ids": [str(item.id) for item in groups],
        "device_type_ids": [str(item.id) for item in types],
    }
    targets = _targets(ctx, DeployTarget(**target))
    artifact = _find_version(ctx, args, targets)
    request = {
        "artifact_id": str(artifact.id),
        "target": target,
        "rollout": _rollout(args),
        "name": args.name,
    }
    prepared = _prepare(ctx, request, targets)
    payload, preview = prepared.payload, prepared.preview
    installs = [item for item in preview.devices if item.action == "install"]
    skipped = [(item.reason or "skipped", item.device_name) for item in preview.devices if item.action == "skip"]
    skipped += [("The device is disabled.", item.name) for item in devices if not item.is_enabled]
    if not installs:
        raise ConflictError("nothing_to_deploy", f"No device would get it. {' '.join(_grouped(skipped))}")
    replaces = [
        (f"{item.current.name} {item.current.version}" if item.current else "Nothing yet", item.device_name)
        for item in installs
    ]
    # Where the last update failed, the device still runs the one before.
    planned = {item.device_id: item.current for item in preview.devices}
    names = {device.id: device.name for device in targets}
    behind = [
        (item.label, names[item.device_id])
        for item in prepared.in_use
        if (current := planned[item.device_id]) and current.deployment_id != item.deployment.id
    ]
    other = {device.id for device in targets if not _made_for(artifact, device)}
    unfit = [item.device_name for item in installs if item.device_id in other]
    chosen = [f"group {item.name}" for item in groups] + [f"type {item.name}" for item in types]
    reboots = preview.kind == "os_update"
    fields: list[tuple[str, str | list[str]]] = [("Software", _software(artifact))]
    if args.name:
        fields.append(("Deployment name", args.name))
    if chosen:
        fields.append(("Chosen by", f"{', '.join(chosen)} (enabled devices only)"))
    fields += [("Installs on, and replaces", _grouped(replaces)), ("Rollout", _rollout_text(args))]
    if behind:
        fields.append(("Last update failed, still runs", _grouped(behind)))
    if unfit:
        fields.append(("Caution", f"This version is made for other device types than the one of {some(unfit)}."))
    if skipped:
        fields.append(("Left out", _grouped(skipped)))
    if payload.overrides or preview.spec.get("secret_env"):
        # Names only: values may be private, and the provider reads the card.
        kept = sorted(payload.overrides) + [f"secret {name}" for name in preview.spec.get("secret_env") or []]
        fields.append(("Keeps the settings the devices have now", ", ".join(kept)))
    if reboots:
        fields.append(("Effect", REBOOTS))
    return Proposal(
        title=f"Deploy {preview.artifact.name} {preview.artifact.version} to "
        f"{len(installs)} device{'' if len(installs) == 1 else 's'}",
        fields=fields,
        arguments={"request": request, "fingerprint": _fingerprint(prepared)},
        danger=reboots or bool(unfit) or _first(payload.rollout, len(installs)) >= _MANY,
    )


def apply_create_deployment(ctx: ToolContext, stored: dict[str, Any]) -> Done:
    request = stored["request"]
    prepared = _prepare(ctx, request, _targets(ctx, DeployTarget(**request["target"])))
    if _fingerprint(prepared) != stored["fingerprint"]:
        raise ConflictError("deployment_changed", "The devices or their software changed since. Ask again.")
    deployment = ctx.services.deployments.create_deployment(**ctx.who, payload=prepared.payload)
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
