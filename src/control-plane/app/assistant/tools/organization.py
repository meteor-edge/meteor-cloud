"""Read tools: documentation, the organization, its people and the audit log."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from pydantic import Field

from app.assistant.tools.base import (
    PAGE_SIZE,
    NoArgs,
    Tool,
    ToolArgs,
    ToolContext,
    find_team,
    pick,
)
from app.core.exceptions import AppError


class DocsArgs(ToolArgs):
    query: str = Field(min_length=1, max_length=300, description="A few English keywords")


class TeamArgs(ToolArgs):
    team: str = Field(max_length=200, description="Team: name or id")


class AuditArgs(ToolArgs):
    action: str | None = Field(
        default=None, max_length=80, description="An action such as rule.create, or a prefix such as device."
    )
    hours: int = Field(default=24, ge=1, le=24 * 90, description="How far back. Default 24")


def search_docs(ctx: ToolContext, args: DocsArgs) -> dict[str, Any]:
    if ctx.services.docs is None:
        raise AppError("docs_unavailable", "The documentation is not installed on this server.", status_code=404)
    sections = ctx.services.docs.search(args.query)
    return {"sections": [pick(section, "title", "url", "text") for section in sections]}


def who_am_i(ctx: ToolContext, _args: NoArgs) -> dict[str, Any]:
    authz = ctx.services.authz
    membership = authz.require_membership(user_id=ctx.actor.id, organization_id=ctx.organization_id)
    access = authz.effective_access(membership)
    return {
        "role": access.role_name,
        "access": "every device" if access.scope.mode == "organization" else "devices in some groups only",
        "permissions": sorted(access.permission_ids),
    }


def get_organization(ctx: ToolContext, _args: NoArgs) -> dict[str, Any]:
    return pick(
        ctx.services.organizations.get_organization(**ctx.who), "name", "description", "member_count", "created_at"
    )


def list_members(ctx: ToolContext, _args: NoArgs) -> dict[str, Any]:
    members = ctx.services.organizations.list_members(**ctx.who)
    return {
        "total": len(members),
        "members": [
            {
                **pick(member, "id", "full_name", "email", "status"),
                "role": member.role_name,
                "device_groups": "all" if member.scope.mode == "organization" else member.scope.device_group_names,
                "teams": [team.name for team in member.teams],
            }
            for member in members[:50]
        ],
    }


def list_teams(ctx: ToolContext, _args: NoArgs) -> dict[str, Any]:
    teams = ctx.services.teams.list_teams(**ctx.who)
    return {"total": len(teams), "teams": [pick(team, "id", "name", "description", "member_count") for team in teams]}


def get_team(ctx: ToolContext, args: TeamArgs) -> dict[str, Any]:
    team = ctx.services.teams.get_team(**ctx.who, team_id=find_team(ctx, args.team).id)
    return {
        **pick(team, "id", "name", "description"),
        "members": [pick(member, "full_name", "email", "role_name") for member in team.members],
    }


def search_audit_log(ctx: ToolContext, args: AuditArgs) -> dict[str, Any]:
    events = ctx.services.audit.list_for_organization(
        **ctx.who, limit=PAGE_SIZE + 1, action=args.action or None, since=ctx.now - timedelta(hours=args.hours)
    )
    return {
        "more": len(events) > PAGE_SIZE,
        "events": [
            pick(event, "created_at", "actor_email", "actor_type", "action", "resource_type", "resource_id", "outcome")
            for event in events[:PAGE_SIZE]
        ],
    }


TOOLS = [
    Tool(
        "search_docs",
        "Search the MeteorCloud documentation. Use it for every question about how something works or is done.",
        DocsArgs,
        search_docs,
    ),
    Tool("who_am_i", "The user's own role and permissions here.", NoArgs, who_am_i),
    Tool("get_organization", "The organization's name and size.", NoArgs, get_organization, "organization.read"),
    Tool("list_members", "People in the organization, with role and email.", NoArgs, list_members, "member.read"),
    Tool("list_teams", "Teams.", NoArgs, list_teams, "team.read"),
    Tool("get_team", "One team with its members.", TeamArgs, get_team, "team.read"),
    Tool(
        "search_audit_log",
        "Who changed what, newest first.",
        AuditArgs,
        search_audit_log,
        # The audit log itself is limited to owners and admins, who are the ones with this permission.
        "assistant.manage",
    ),
]
