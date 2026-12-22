"""Write tools: devices, their groups, and how new ones join."""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

from pydantic import Field

from app.assistant.tools.base import (
    Done,
    Proposal,
    ToolArgs,
    ToolContext,
    WriteTool,
    find_device,
    find_group,
    find_token,
    find_type,
)
from app.core.exceptions import AppError, ConflictError, NotFoundError, ValidationAppError
from app.devices.schemas import (
    DeviceGroupCreateRequest,
    DeviceGroupUpdateRequest,
    DeviceUpdateRequest,
    EnrollmentApproveRequest,
    EnrollmentBulkApproveRequest,
    EnrollmentBulkRejectRequest,
    RegistrationTokenCreateRequest,
)

_DEVICE = "Device: name or id"
_GROUP = "Device group: name or id"
_TYPE = "Device type: name or id"
_NO_GROUP = "no group"

NAME = Field(min_length=1, max_length=120)
NEW_NAME = Field(default=None, min_length=1, max_length=120)
DESCRIPTION = Field(default=None, max_length=2000)


class UpdateDeviceArgs(ToolArgs):
    device: str = Field(max_length=200, description=_DEVICE)
    new_name: str | None = Field(default=None, min_length=1, max_length=255)
    type: str | None = Field(default=None, max_length=200, description=_TYPE)
    set_labels: dict[str, str] | None = Field(default=None, description="Labels to add or change")
    remove_labels: list[str] | None = Field(default=None, max_length=25, description="Label names")


class MoveDevicesArgs(ToolArgs):
    devices: list[str] = Field(min_length=1, max_length=25, description="Names or ids")
    group: str | None = Field(
        default=None, max_length=200, description=_GROUP + ". Leave out to take them out of their group"
    )


class DeviceSwitchArgs(ToolArgs):
    device: str = Field(max_length=200, description=_DEVICE)
    enabled: bool


class CreateGroupArgs(ToolArgs):
    name: str = NAME
    description: str | None = DESCRIPTION


class UpdateGroupArgs(ToolArgs):
    group: str = Field(max_length=200, description=_GROUP)
    new_name: str | None = NEW_NAME
    description: str | None = DESCRIPTION


class CreateTokenArgs(ToolArgs):
    name: str = NAME
    group: str | None = Field(default=None, max_length=200, description=_GROUP + " that new devices join")
    type: str | None = Field(default=None, max_length=200, description=_TYPE + " that new devices get")
    valid_days: int = Field(default=7, ge=1, le=365)
    max_uses: int | None = Field(default=None, ge=1, le=100_000, description="How many devices may use it")


class TokenArgs(ToolArgs):
    token: str = Field(max_length=200, description="Registration token: its name or id, never the secret")


class ApproveArgs(ToolArgs):
    request_ids: list[uuid.UUID] = Field(min_length=1, max_length=25, description="From list_enrollment_requests")
    name: str | None = Field(
        default=None, min_length=1, max_length=255, description="Device name, only with a single request"
    )
    group: str | None = Field(default=None, max_length=200, description=_GROUP)
    type: str | None = Field(default=None, max_length=200, description=_TYPE)


class RejectArgs(ToolArgs):
    request_ids: list[uuid.UUID] = Field(min_length=1, max_length=25, description="From list_enrollment_requests")
    reason: str | None = Field(default=None, max_length=500)


# ---- devices -----------------------------------------------------------------------


def update_device(ctx: ToolContext, args: UpdateDeviceArgs) -> Proposal:
    device = find_device(ctx, args.device)
    ctx.require("device.update", device.device_group_id)
    fields: list[tuple[str, str]] = []
    stored: dict[str, Any] = {"device_id": str(device.id)}
    if args.new_name and args.new_name != device.name:
        fields.append(("Name", f"{device.name} → {args.new_name}"))
        stored["name"] = args.new_name
    if args.type:
        kind = find_type(ctx, args.type)
        if kind.id != device.device_type_id:
            fields.append(("Type", f"{_type_name(ctx, device.device_type_id)} → {kind.name}"))
            stored["device_type_id"] = str(kind.id)
    labels = {key: value for key, value in (args.set_labels or {}).items() if device.labels.get(key) != value}
    removed = [key for key in args.remove_labels or [] if key in device.labels and key not in labels]
    if labels:
        fields.append(("Set labels", "\n".join(f"{key}: {value}" for key, value in labels.items())))
        stored["set_labels"] = labels
    if removed:
        fields.append(("Remove labels", ", ".join(removed)))
        stored["remove_labels"] = removed
    if not fields:
        raise ValidationAppError("no_change", "The device already is like that, or nothing to change was given.")
    return Proposal(title=f"Change device “{device.name}”", fields=fields, arguments=stored)


def _type_name(ctx: ToolContext, type_id: uuid.UUID | None) -> str:
    if type_id is None:
        return "no type"
    return next((t.name for t in ctx.services.fleet.list_device_types(**ctx.who) if t.id == type_id), "another type")


def apply_update_device(ctx: ToolContext, stored: dict[str, Any]) -> Done:
    fleet = ctx.services.fleet
    device_id = uuid.UUID(stored["device_id"])
    change = {key: stored[key] for key in ("name", "device_type_id") if key in stored}
    if "set_labels" in stored or "remove_labels" in stored:
        # The API replaces all labels: start from what is there now.
        labels = fleet.get_device(**ctx.who, device_id=device_id).labels | stored.get("set_labels", {})
        change["labels"] = {key: labels[key] for key in labels if key not in stored.get("remove_labels", [])}
    device = fleet.update_device(**ctx.who, device_id=device_id, payload=DeviceUpdateRequest(**change))
    return Done({"device_id": device.id, "name": device.name}, path=f"/devices/{device.id}")


def move_devices(ctx: ToolContext, args: MoveDevicesArgs) -> Proposal:
    group = find_group(ctx, args.group) if args.group else None
    target = group.id if group else None
    ctx.require("device.update", target)
    names = {item.id: item.name for item in ctx.services.fleet.list_device_groups(**ctx.who)}
    moved = {}
    for wanted in args.devices:
        device = find_device(ctx, wanted)
        if device.device_group_id != target:
            ctx.require("device.update", device.device_group_id)
            moved[device.id] = f"{device.name} (from {names.get(device.device_group_id, _NO_GROUP)})"
    if not moved:
        raise ValidationAppError("no_change", "The devices are already there.")
    count = f"{len(moved)} device{'' if len(moved) == 1 else 's'}"
    title = f"Move {count} to group “{group.name}”" if group else f"Take {count} out of the group"
    return Proposal(
        title=title,
        fields=[
            ("Devices", "\n".join(moved.values())),
            ("Effect", "Rules, deployments and members limited to a group follow the device's group."),
        ],
        arguments={"device_ids": [str(id_) for id_ in moved], "group_id": str(target) if target else None},
    )


def apply_move_devices(ctx: ToolContext, stored: dict[str, Any]) -> Done:
    target = stored["group_id"]
    payload = DeviceUpdateRequest(device_group_id=target) if target else DeviceUpdateRequest(clear_device_group=True)
    done, problems = 0, []
    for device_id in stored["device_ids"]:
        try:
            ctx.services.fleet.update_device(**ctx.who, device_id=uuid.UUID(device_id), payload=payload)
            done += 1
        except AppError as exc:
            problems.append(exc)
    if not done:
        raise problems[0]
    note = f"{len(problems)} not moved: {problems[0].message}" if problems else None
    return Done({"moved": done, "problems": note}, path=f"/device-groups/{target}" if target else "/devices", note=note)


def set_device_enabled(ctx: ToolContext, args: DeviceSwitchArgs) -> Proposal:
    device = find_device(ctx, args.device)
    ctx.require("device.update", device.device_group_id)
    if device.is_enabled == args.enabled:
        raise ValidationAppError("no_change", f"The device is already {'enabled' if args.enabled else 'disabled'}.")
    effect = (
        "The device may connect again."
        if args.enabled
        else "The device is cut off: it cannot send data, get deployments or be reached until it is enabled again."
    )
    return Proposal(
        title=f"{'Enable' if args.enabled else 'Disable'} device “{device.name}”",
        fields=[("Effect", effect)],
        arguments={"device_id": str(device.id), "enabled": args.enabled},
        danger=not args.enabled,
    )


def apply_set_device_enabled(ctx: ToolContext, stored: dict[str, Any]) -> Done:
    device = ctx.services.fleet.set_device_enabled(
        **ctx.who, device_id=uuid.UUID(stored["device_id"]), enabled=stored["enabled"]
    )
    return Done({"device_id": device.id, "enabled": device.is_enabled}, path=f"/devices/{device.id}")


# ---- groups ----------------------------------------------------------------------------


def _group_name_free(ctx: ToolContext, name: str) -> None:
    if any(group.name.casefold() == name.casefold() for group in ctx.services.fleet.list_device_groups(**ctx.who)):
        raise ConflictError("device_group_exists", "A device group with this name already exists.")


def create_device_group(ctx: ToolContext, args: CreateGroupArgs) -> Proposal:
    ctx.require("device_group.create")
    _group_name_free(ctx, args.name)
    return Proposal(
        title=f"Create device group “{args.name}”",
        fields=[("Description", args.description)] if args.description else [],
        arguments={"name": args.name, "description": args.description},
    )


def apply_create_device_group(ctx: ToolContext, stored: dict[str, Any]) -> Done:
    group = ctx.services.fleet.create_device_group(**ctx.who, payload=DeviceGroupCreateRequest(**stored))
    return Done({"group_id": group.id, "name": group.name}, path=f"/device-groups/{group.id}")


def update_device_group(ctx: ToolContext, args: UpdateGroupArgs) -> Proposal:
    group = find_group(ctx, args.group)
    ctx.require("device_group.update", group.id)
    fields, change = [], {}
    if args.new_name and args.new_name != group.name:
        if args.new_name.casefold() != group.name.casefold():
            _group_name_free(ctx, args.new_name)
        fields.append(("Name", f"{group.name} → {args.new_name}"))
        change["name"] = args.new_name
    if args.description is not None and args.description != (group.description or ""):
        fields.append(("Description", args.description or "removed"))
        change["description"] = args.description or None
    if not fields:
        raise ValidationAppError("no_change", "The group already is like that, or nothing to change was given.")
    return Proposal(
        title=f"Change device group “{group.name}”",
        fields=fields,
        arguments={"group_id": str(group.id), "change": change},
    )


def apply_update_device_group(ctx: ToolContext, stored: dict[str, Any]) -> Done:
    group = ctx.services.fleet.update_device_group(
        **ctx.who, group_id=uuid.UUID(stored["group_id"]), payload=DeviceGroupUpdateRequest(**stored["change"])
    )
    return Done({"group_id": group.id, "name": group.name}, path=f"/device-groups/{group.id}")


# ---- how devices join ----------------------------------------------------------------------


def create_registration_token(ctx: ToolContext, args: CreateTokenArgs) -> Proposal:
    ctx.require("device.create")
    group = find_group(ctx, args.group) if args.group else None
    kind = find_type(ctx, args.type) if args.type else None
    return Proposal(
        title=f"Create registration token “{args.name}”",
        fields=[
            ("Effect", "Whoever has the token can add devices. It is shown here once, after you confirm."),
            ("Valid for", f"{args.valid_days} day{'' if args.valid_days == 1 else 's'}"),
            ("Devices", f"up to {args.max_uses}" if args.max_uses else "any number"),
            *([("Group", group.name)] if group else []),
            *([("Type", kind.name)] if kind else []),
        ],
        arguments={
            "name": args.name,
            "valid_days": args.valid_days,
            "max_uses": args.max_uses,
            "device_group_id": str(group.id) if group else None,
            "device_type_id": str(kind.id) if kind else None,
        },
    )


def apply_create_registration_token(ctx: ToolContext, stored: dict[str, Any]) -> Done:
    expires_at = ctx.now + timedelta(days=stored["valid_days"])
    created = ctx.services.fleet.create_registration_token(
        **ctx.who,
        payload=RegistrationTokenCreateRequest(
            name=stored["name"],
            device_type_id=stored["device_type_id"],
            device_group_id=stored["device_group_id"],
            max_uses=stored["max_uses"],
            expires_at=expires_at,
        ),
    )
    return Done(
        {"token_id": created.id, "name": created.name, "expires_at": expires_at, "secret": "shown to the user only"},
        path="/registration-tokens",
        secret=created.token,
    )


def revoke_registration_token(ctx: ToolContext, args: TokenArgs) -> Proposal:
    ctx.require("device.create")
    token = find_token(ctx, args.token)
    if token.revoked_at is not None:
        raise ValidationAppError("no_change", "The token is already revoked.")
    return Proposal(
        title=f"Revoke registration token “{token.name}”",
        fields=[("Effect", "No device can join with it any more. Devices that already joined keep working.")],
        arguments={"token_id": str(token.id)},
    )


def apply_revoke_registration_token(ctx: ToolContext, stored: dict[str, Any]) -> Done:
    token = ctx.services.fleet.revoke_registration_token(**ctx.who, token_id=uuid.UUID(stored["token_id"]))
    return Done({"token_id": token.id, "revoked": True}, path="/registration-tokens")


def _pending(ctx: ToolContext, wanted: list[uuid.UUID]) -> list[Any]:
    ctx.require("device.create")
    pending = {item.id: item for item in ctx.services.fleet.list_enrollment_requests(**ctx.who, status="pending")}
    missing = [str(id_) for id_ in wanted if id_ not in pending]
    if missing:
        raise NotFoundError("enrollment_request_not_found", f"Not waiting for approval: {', '.join(missing)}")
    return [pending[id_] for id_ in dict.fromkeys(wanted)]


def _identity(request: Any) -> str:
    """What tells this device from another. All of it is what the device says about itself."""
    parts = [
        f"serial {request.serial_number}" if request.serial_number else None,
        f"MAC {request.mac_addresses[0]}" if request.mac_addresses else None,
        request.hardware_model,
    ]
    name = request.suggested_name or request.requested_name or request.hostname or "unnamed device"
    return f"{name}: {', '.join(part for part in parts if part) or 'no serial number or MAC reported'}"


def approve_enrollments(ctx: ToolContext, args: ApproveArgs) -> Proposal:
    requests = _pending(ctx, args.request_ids)
    if args.name and len(requests) > 1:
        raise ValidationAppError("invalid_arguments", "A name goes with a single request only.")
    group = find_group(ctx, args.group) if args.group else None
    kind = find_type(ctx, args.type) if args.type else None
    return Proposal(
        title=f"Let {len(requests)} device{'' if len(requests) == 1 else 's'} join",
        fields=[
            ("Devices", "\n".join(_identity(request) for request in requests)),
            *([("Name", args.name)] if args.name else []),
            *([("Group", group.name)] if group else []),
            *([("Type", kind.name)] if kind else []),
            ("Effect", "They get credentials and join the organization. Check that you know them."),
        ],
        arguments={
            "request_ids": [str(request.id) for request in requests],
            "name": args.name,
            "device_group_id": str(group.id) if group else None,
            "device_type_id": str(kind.id) if kind else None,
        },
    )


def apply_approve_enrollments(ctx: ToolContext, stored: dict[str, Any]) -> Done:
    chosen = {key: stored[key] for key in ("device_group_id", "device_type_id")}
    if stored["name"]:
        ctx.services.fleet.approve_enrollment_request(
            **ctx.who,
            request_id=uuid.UUID(stored["request_ids"][0]),
            payload=EnrollmentApproveRequest(name=stored["name"], **chosen),
        )
        return Done({"approved": 1}, path="/enrollment")
    result = ctx.services.fleet.bulk_approve_enrollment_requests(
        **ctx.who, payload=EnrollmentBulkApproveRequest(request_ids=stored["request_ids"], **chosen)
    )
    return _reviewed("approved", result)


def reject_enrollments(ctx: ToolContext, args: RejectArgs) -> Proposal:
    requests = _pending(ctx, args.request_ids)
    return Proposal(
        title=f"Reject {len(requests)} device{'' if len(requests) == 1 else 's'}",
        fields=[
            ("Devices", "\n".join(_identity(request) for request in requests)),
            *([("Reason", args.reason)] if args.reason else []),
        ],
        arguments={"request_ids": [str(request.id) for request in requests], "reason": args.reason},
    )


def apply_reject_enrollments(ctx: ToolContext, stored: dict[str, Any]) -> Done:
    result = ctx.services.fleet.bulk_reject_enrollment_requests(
        **ctx.who, payload=EnrollmentBulkRejectRequest(request_ids=stored["request_ids"], reason=stored["reason"])
    )
    return _reviewed("rejected", result)


def _reviewed(word: str, result: Any) -> Done:
    if not result.updated:
        raise ConflictError("enrollment_request_not_pending", "These requests no longer wait for a decision.")
    skipped = len(result.skipped)
    note = f"{skipped} not {word}: no longer waiting for a decision" if skipped else None
    return Done({word: len(result.updated), "problems": note}, path="/enrollment", note=note)


TOOLS = [
    WriteTool(
        "update_device",
        "Propose a new name, type or labels for a device. For its group use move_devices.",
        UpdateDeviceArgs,
        update_device,
        "device.update",
        apply=apply_update_device,
    ),
    WriteTool(
        "move_devices",
        "Propose to put devices in a device group, or take them out of theirs.",
        MoveDevicesArgs,
        move_devices,
        "device.update",
        apply=apply_move_devices,
    ),
    WriteTool(
        "set_device_enabled",
        "Propose to disable a device (cut it off) or enable it again.",
        DeviceSwitchArgs,
        set_device_enabled,
        "device.update",
        apply=apply_set_device_enabled,
    ),
    WriteTool(
        "create_device_group",
        "Propose a new device group. Move devices into it after it was confirmed.",
        CreateGroupArgs,
        create_device_group,
        "device_group.create",
        apply=apply_create_device_group,
    ),
    WriteTool(
        "update_device_group",
        "Propose a new name or description for a device group.",
        UpdateGroupArgs,
        update_device_group,
        "device_group.update",
        apply=apply_update_device_group,
    ),
    WriteTool(
        "create_registration_token",
        "Propose a registration token, with which devices join. The secret appears on the card after Confirm; "
        "you never see it.",
        CreateTokenArgs,
        create_registration_token,
        "device.create",
        apply=apply_create_registration_token,
    ),
    WriteTool(
        "revoke_registration_token",
        "Propose to revoke a registration token.",
        TokenArgs,
        revoke_registration_token,
        "device.create",
        apply=apply_revoke_registration_token,
    ),
    WriteTool(
        "approve_enrollments",
        "Propose to let waiting devices join.",
        ApproveArgs,
        approve_enrollments,
        "device.create",
        apply=apply_approve_enrollments,
    ),
    WriteTool(
        "reject_enrollments",
        "Propose to turn away waiting devices.",
        RejectArgs,
        reject_enrollments,
        "device.create",
        apply=apply_reject_enrollments,
    ),
]
