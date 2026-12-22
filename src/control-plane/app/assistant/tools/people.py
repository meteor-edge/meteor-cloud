"""Write tools: members and teams."""

from __future__ import annotations

import uuid
from typing import Any, Literal

from pydantic import EmailStr, Field

from app.assistant.tools.base import (
    Done,
    Proposal,
    ToolArgs,
    ToolContext,
    WriteTool,
    find_group,
    find_member,
    find_team,
)
from app.core.exceptions import AppError, ConflictError, ValidationAppError
from app.tenancy.schemas import (
    MemberAddRequest,
    MemberRoleUpdateRequest,
    MemberScopeRequest,
    TeamCreateRequest,
    TeamUpdateRequest,
)

RoleName = Literal["viewer", "developer", "operator", "admin", "owner"]
_POWERFUL = ("admin", "owner")
_GROUPS = "Names of the device groups to limit the member to"
_MEMBERS = "Emails or names of members"


class InviteArgs(ToolArgs):
    email: EmailStr
    role: RoleName
    device_groups: list[str] | None = Field(
        default=None, max_length=25, description=_GROUPS + ". Leave out for all devices"
    )


class MemberAccessArgs(ToolArgs):
    member: str = Field(max_length=255, description="Member: email, name or id")
    role: RoleName | None = None
    device_groups: list[str] | None = Field(default=None, min_length=1, max_length=25, description=_GROUPS)
    all_devices: bool | None = Field(default=None, description="true: no longer limited to device groups")


class CreateTeamArgs(ToolArgs):
    name: str = Field(min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=2000)
    members: list[str] | None = Field(default=None, max_length=25, description=_MEMBERS)


class UpdateTeamArgs(ToolArgs):
    team: str = Field(max_length=200, description="Team: name or id")
    new_name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=2000)
    add_members: list[str] | None = Field(default=None, max_length=25, description=_MEMBERS)
    remove_members: list[str] | None = Field(default=None, max_length=25, description=_MEMBERS)


def _groups(ctx: ToolContext, wanted: list[str]) -> list[Any]:
    return list({group.id: group for group in (find_group(ctx, name) for name in wanted)}.values())


def _only_in(names: list[str]) -> str:
    return f"only in {', '.join(names)}" if names else "all devices"


def _access(scope: Any) -> str:
    """A limit to a group that was deleted since is still a limit."""
    if scope.mode != "organization" and not scope.device_group_names:
        return "none (limited to deleted groups)"
    return _only_in(scope.device_group_names)


def _people(members: list[Any]) -> list[str]:
    return [f"{member.full_name} ({member.email})" for member in members]


# ---- members ------------------------------------------------------------------------


def invite_member(ctx: ToolContext, args: InviteArgs) -> Proposal:
    groups = _groups(ctx, args.device_groups or [])
    stored = {"email": args.email, "role": args.role, "device_group_ids": [str(group.id) for group in groups]}
    try:
        ctx.services.organizations.check_add_member(**ctx.who, payload=_new_member(stored))
    except ValidationAppError as exc:
        if exc.code != "member_account_details_required":
            raise
        raise ValidationAppError(
            "no_account",
            "This person has no account yet. Add them on the Members page, where a first password is set.",
        ) from exc
    return Proposal(
        title=f"Add {args.email} to the organization",
        fields=[
            # Not the person's name: the user may not know it, and nobody was added yet.
            ("Role", args.role),
            ("Devices", _only_in([group.name for group in groups])),
        ],
        arguments=stored,
        danger=args.role in _POWERFUL,
    )


def _new_member(stored: dict[str, Any]) -> MemberAddRequest:
    # Never a name or password: only people who have an account can be added this way.
    return MemberAddRequest(
        email=stored["email"],
        role=stored["role"],
        scope=MemberScopeRequest(device_group_ids=stored["device_group_ids"]),
    )


def apply_invite_member(ctx: ToolContext, stored: dict[str, Any]) -> Done:
    member = ctx.services.organizations.add_member(**ctx.who, payload=_new_member(stored))
    return Done({"member_id": member.id, "email": member.email, "role": member.role_name}, path="/members")


def change_member_access(ctx: ToolContext, args: MemberAccessArgs) -> Proposal:
    if args.device_groups and args.all_devices:
        raise ValidationAppError("invalid_arguments", "Use either device_groups or all_devices.")
    member = find_member(ctx, args.member)
    fields: list[tuple[str, str | list[str]]] = [("Member", f"{member.full_name} ({member.email})")]
    change: dict[str, Any] = {}
    if args.role and args.role != member.role.value:
        fields.append(("Role", f"{member.role.value} → {args.role}"))
        change["role"] = args.role
    if args.device_groups or args.all_devices:
        groups = _groups(ctx, args.device_groups or [])
        if {group.id for group in groups} != set(member.scope.device_group_ids):
            now = _access(member.scope)
            fields.append(("Devices", f"{now} → {_only_in([group.name for group in groups])}"))
            change["scope"] = {"device_group_ids": [str(group.id) for group in groups]}
    if not change:
        raise ValidationAppError("no_change", "The member already has this access, or nothing to change was given.")
    ctx.services.organizations.check_change_role(
        **ctx.who, membership_id=member.id, payload=MemberRoleUpdateRequest(**change)
    )
    own = member.user_id == ctx.actor.id
    if own:
        fields.append(("Note", "This is your own access. You may not be able to undo it yourself."))
    return Proposal(
        title=f"Change the access of {member.full_name}",
        fields=fields,
        arguments={"member_id": str(member.id), "change": change, "was": _seen(member)},
        danger=own or member.role.value in _POWERFUL or args.role in _POWERFUL,
    )


def _seen(member: Any) -> dict[str, Any]:
    return {"role": member.role.value, "device_group_ids": sorted(str(id_) for id_ in member.scope.device_group_ids)}


def apply_change_member_access(ctx: ToolContext, stored: dict[str, Any]) -> Done:
    organizations = ctx.services.organizations
    member_id = uuid.UUID(stored["member_id"])
    member = next((item for item in organizations.list_members(**ctx.who) if item.id == member_id), None)
    if member is not None and _seen(member) != stored["was"]:
        raise ConflictError("member_changed", "The member's access was changed in the meantime. Ask again.")
    changed = organizations.change_role(
        **ctx.who, membership_id=member_id, payload=MemberRoleUpdateRequest(**stored["change"])
    )
    return Done(
        {
            "email": changed.email,
            "role": changed.role_name,
            "devices": _access(changed.scope),
        },
        path="/members",
    )


# ---- teams ------------------------------------------------------------------------------


def _team_name_free(ctx: ToolContext, name: str) -> None:
    if any(team.name.casefold() == name.casefold() for team in ctx.services.teams.list_teams(**ctx.who)):
        raise ConflictError("team_exists", "A team with this name already exists.")


def _find_members(ctx: ToolContext, wanted: list[str] | None) -> list[Any]:
    return list({member.id: member for member in (find_member(ctx, name) for name in wanted or [])}.values())


def create_team(ctx: ToolContext, args: CreateTeamArgs) -> Proposal:
    _team_name_free(ctx, args.name)
    members = _find_members(ctx, args.members)
    return Proposal(
        title=f"Create team “{args.name}”",
        fields=[
            *([("Description", args.description)] if args.description else []),
            ("Members", _people(members) or "none yet"),
        ],
        arguments={
            "name": args.name,
            "description": args.description,
            "membership_ids": [str(member.id) for member in members],
        },
    )


def apply_create_team(ctx: ToolContext, stored: dict[str, Any]) -> Done:
    team = ctx.services.teams.create_team(**ctx.who, payload=TeamCreateRequest(**stored))
    return Done({"team_id": team.id, "name": team.name}, path=f"/teams/{team.id}")


def update_team(ctx: ToolContext, args: UpdateTeamArgs) -> Proposal:
    team = ctx.services.teams.get_team(**ctx.who, team_id=find_team(ctx, args.team).id)
    here = {member.membership_id for member in team.members}
    added = [member for member in _find_members(ctx, args.add_members) if member.id not in here]
    removed = [member for member in _find_members(ctx, args.remove_members) if member.id in here]
    fields, change = [], {}
    if args.new_name and args.new_name != team.name:
        if args.new_name.casefold() != team.name.casefold():
            _team_name_free(ctx, args.new_name)
        fields.append(("Name", f"{team.name} → {args.new_name}"))
        change["name"] = args.new_name
    if args.description is not None and args.description != (team.description or ""):
        fields.append(("Description", args.description or "removed"))
        change["description"] = args.description or None
    if added:
        fields.append(("Add", _people(added)))
    if removed:
        fields.append(("Remove", _people(removed)))
    if not fields:
        raise ValidationAppError("no_change", "The team already is like that, or nothing to change was given.")
    return Proposal(
        title=f"Change team “{team.name}”",
        fields=fields,
        arguments={
            "team_id": str(team.id),
            "change": change,
            "add": [str(member.id) for member in added],
            "remove": [str(member.id) for member in removed],
        },
    )


def apply_update_team(ctx: ToolContext, stored: dict[str, Any]) -> Done:
    teams, team_id = ctx.services.teams, uuid.UUID(stored["team_id"])
    steps = [
        *(
            [lambda: teams.update_team(**ctx.who, team_id=team_id, payload=TeamUpdateRequest(**stored["change"]))]
            if stored["change"]
            else []
        ),
        *(
            lambda id_=id_: teams.add_member(**ctx.who, team_id=team_id, membership_id=uuid.UUID(id_))
            for id_ in stored["add"]
        ),
        *(
            lambda id_=id_: teams.remove_member(**ctx.who, team_id=team_id, membership_id=uuid.UUID(id_))
            for id_ in stored["remove"]
        ),
    ]
    problems = []
    for step in steps:
        try:
            step()
        except AppError as exc:
            problems.append(exc)
    if len(problems) == len(steps):
        raise problems[0]
    note = f"{len(problems)} of {len(steps)} changes not made: {problems[0].message}" if problems else None
    return Done({"team_id": team_id, "problems": note}, path=f"/teams/{team_id}", note=note)


TOOLS = [
    WriteTool(
        "invite_member",
        "Propose to add someone who already has an account to the organization.",
        InviteArgs,
        invite_member,
        "member.invite",
        apply=apply_invite_member,
    ),
    WriteTool(
        "change_member_access",
        "Propose another role for a member, or which device groups the member may see.",
        MemberAccessArgs,
        change_member_access,
        "member.update",
        apply=apply_change_member_access,
    ),
    WriteTool(
        "create_team",
        "Propose a new team, with members if wanted.",
        CreateTeamArgs,
        create_team,
        "team.create",
        apply=apply_create_team,
    ),
    WriteTool(
        "update_team",
        "Propose to rename or describe a team, or to add and remove its members.",
        UpdateTeamArgs,
        update_team,
        "team.update",
        apply=apply_update_team,
    ),
]
