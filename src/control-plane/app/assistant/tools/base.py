"""What a tool is: a name, typed arguments and a function that calls a domain service as the user."""

from __future__ import annotations

import json
import logging
import unicodedata
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, ValidationError

from app.artifacts.service import ArtifactService
from app.assistant.docs_index import DocsIndex
from app.audit.service import AuditRecorder
from app.authorization.service import AuthzService
from app.core.exceptions import AppError
from app.deployments.service import DeploymentService
from app.deployments.software_service import DeviceSoftwareService
from app.device_actions.service import DeviceActionService
from app.devices.service import FleetService
from app.identity.models import User
from app.ports.data_plane import DataPlaneApi
from app.rules.service import RuleService
from app.tenancy.service import OrganizationService
from app.tenancy.teams import TeamService

logger = logging.getLogger("app.assistant")

PAGE_SIZE = 25
MAX_STRING = 500
MAX_RESULT_BYTES = 12_000


@dataclass(frozen=True)
class ToolServices:
    """The services tools may call. Everything else is out of the assistant's reach."""

    authz: AuthzService
    fleet: FleetService
    rules: RuleService
    deployments: DeploymentService
    software: DeviceSoftwareService
    device_actions: DeviceActionService
    organizations: OrganizationService
    teams: TeamService
    artifacts: ArtifactService
    audit: AuditRecorder
    data_plane: DataPlaneApi | None
    docs: DocsIndex | None


@dataclass(frozen=True)
class ToolContext:
    actor: User
    organization_id: uuid.UUID
    services: ToolServices
    now: datetime

    @property
    def who(self) -> dict[str, Any]:
        """The arguments every service method takes, so its own permission checks apply."""
        return {"actor": self.actor, "organization_id": self.organization_id}

    @property
    def _membership(self) -> Any:
        return self.services.authz.require_membership(user_id=self.actor.id, organization_id=self.organization_id)

    @property
    def permissions(self) -> frozenset[str]:
        return self.services.authz.permission_ids_for_role(self._membership.role_id)

    def require(self, permission: str, device_group_id: uuid.UUID | None = None) -> None:
        """For proposals: what the service will check, before the person sees a card that must fail."""
        self.services.authz.require(self._membership, permission, device_group_id=device_group_id)

    def require_role(self, permission: str) -> None:
        """The role only, before it is known which device group this is about."""
        self.services.authz.require_role_permission(self._membership, permission)

    @property
    def sees_all_devices(self) -> bool:
        """False for a member limited to some device groups."""
        return self.services.authz.scope_for(self._membership).mode == "organization"


class ToolArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class NoArgs(ToolArgs):
    pass


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    args: type[ToolArgs]
    run: Callable[[ToolContext, Any], Any]
    # Role permission that makes the tool worth offering. The service checks again. None: everyone.
    permission: str | None = None

    def spec(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": _plain_schema(self.args.model_json_schema()),
            },
        }


@dataclass(frozen=True)
class Proposal:
    """A change that is ready to run, and what its card says. Nothing has happened yet."""

    title: str
    # (label, value or lines). The person decides by these, so every effect must be in them.
    fields: list[tuple[str, str | list[str]]]
    # What ``apply`` gets when it is confirmed: JSON values, with ids instead of names.
    arguments: dict[str, Any]
    danger: bool = False

    def card(self) -> dict[str, Any]:
        """What the card shows. Names come from devices and other people: none may fake a line of its own."""
        fields = [
            (label, "\n".join(map(one_line, value)) if isinstance(value, list) else one_line(value))
            for label, value in self.fields
        ]
        return {"title": one_line(self.title), "fields": fields, "danger": self.danger}


def one_line(text: str) -> str:
    """Without line breaks and invisible characters, which could change how the rest reads."""
    return "".join(char for char in " ".join(text.split()) if not unicodedata.category(char).startswith("C"))


@dataclass(frozen=True)
class Done:
    """What a confirmed change did."""

    result: dict[str, Any]
    # Console page to look at, below /organizations/<id>.
    path: str | None = None
    # What the person must know besides "Done", such as the part that could not be done.
    note: str | None = None
    # Shown on the card once. Never stored, and never given to the model.
    secret: str | None = field(default=None, repr=False)


@dataclass(frozen=True, kw_only=True)
class WriteTool(Tool):
    """``run`` checks the request and returns a ``Proposal``. ``apply`` runs after the person confirmed."""

    apply: Callable[[ToolContext, dict[str, Any]], Done]


def _plain_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Pydantic's schema without $ref, "or null", titles and defaults: small models read it better."""
    definitions = schema.get("$defs", {})

    def plain(node: Any) -> Any:
        if isinstance(node, list):
            return [plain(item) for item in node]
        if not isinstance(node, dict):
            return node
        if "$ref" in node:
            target = definitions[node["$ref"].rsplit("/", 1)[-1]]
            return plain({**target, **{k: v for k, v in node.items() if k != "$ref"}})
        options = [option for option in node.get("anyOf", []) if option != {"type": "null"}]
        if len(options) == 1:
            return plain({**options[0], **{k: v for k, v in node.items() if k != "anyOf"}})
        return {
            # A property may itself be called "title" or "default": only drop the keywords.
            key: {name: plain(child) for name, child in value.items()} if key == "properties" else plain(value)
            for key, value in node.items()
            if key not in {"$defs", "title", "default"}
        }

    return plain({"properties": {}, **schema})


def pick(source: Any, *fields: str) -> dict[str, Any]:
    """Only the named fields, and only the ones with a value. Nothing reaches the model by accident."""
    out = {}
    for name in fields:
        value = getattr(source, name)
        if value is not None and value != [] and value != {}:
            out[name] = value
    return out


def _short(value: Any, limit: int) -> Any:
    if isinstance(value, str):
        return value if len(value) <= limit else value[:limit] + "…"
    if isinstance(value, dict):
        return {str(_short(str(key), limit)): _short(item, limit) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_short(item, limit) for item in value]
    return value


def _json(value: Any) -> str:
    def default(item: Any) -> Any:
        if isinstance(item, BaseModel):
            return item.model_dump(mode="json")
        if isinstance(item, datetime):
            return item.isoformat(timespec="seconds")
        return str(item)

    return json.dumps(value, default=default, ensure_ascii=False, separators=(",", ":"))


def render(payload: Any, *, max_string: int = MAX_STRING, max_bytes: int = MAX_RESULT_BYTES) -> str:
    """The JSON the model gets, never larger than ``max_bytes``; says so when something was left out."""
    # Round trip first: only plain JSON values are left to shorten.
    data = _short(json.loads(_json(payload)), max_string)
    text = _json(data)
    while len(text.encode()) > max_bytes:
        lists = [key for key, value in data.items() if isinstance(value, list) and len(value) > 1]
        if not lists:
            return _json({"truncated": True, "text": text.encode()[: max_bytes // 2].decode(errors="ignore")})
        longest = max(lists, key=lambda key: len(_json(data[key])))
        data[longest] = data[longest][: len(data[longest]) // 2]
        data["truncated"] = True
        text = _json(data)
    return text


def error(code: str, message: str) -> str:
    return _json({"error": code, "message": message[:1000]})


def clean(value: Any) -> Any:
    """Text, or the texts in a JSON value, without what PostgreSQL cannot store: NUL and half characters."""
    if isinstance(value, str):
        return value.replace("\x00", "").encode("utf-8", "replace").decode()
    if isinstance(value, list):
        return [clean(item) for item in value]
    if isinstance(value, dict):
        return {clean(key): clean(item) for key, item in value.items()}
    return value


def _problems(exc: ValidationError) -> str:
    return "; ".join(
        f"{'.'.join(str(part) for part in item['loc']) or 'arguments'}: {item['msg']}" for item in exc.errors()[:5]
    )


def run_tool(tool: Tool | None, arguments: str, context: ToolContext) -> str | Proposal:
    """Run one call the model asked for. Every failure becomes a result it can explain."""
    if tool is None:
        return error("unknown_tool", "There is no such tool, or this user's role does not allow it.")
    try:
        given = clean(json.loads(arguments.strip() or "{}"))
        if isinstance(given, dict):
            # Models write null for "not given".
            given = {key: value for key, value in given.items() if value is not None}
        parsed = tool.args.model_validate(given)
    except json.JSONDecodeError:
        return error("invalid_arguments", "The arguments are not valid JSON.")
    except ValidationError as exc:
        return error("invalid_arguments", _problems(exc))
    try:
        result = tool.run(context, parsed)
        if isinstance(result, Proposal):
            return result
        return render(result, max_string=1500 if tool.name == "search_docs" else MAX_STRING)
    except AppError as exc:
        return error(exc.code, exc.message)
    except ValidationError as exc:
        # A write tool builds the API's own request, which may be stricter than its arguments.
        return error("invalid_arguments", _problems(exc))
    except Exception:
        logger.exception("assistant tool %s failed", tool.name)
        return error("internal_error", "This tool failed. Do not guess its result.")


# ---- finding things by the name people use -------------------------------------


def choose(kind: str, wanted: str, items: Iterable[Any], names: Callable[[Any], tuple[Any, ...]], hint: str) -> Any:
    items = list(items)
    key = wanted.casefold()
    exact = [item for item in items if key in {str(name).casefold() for name in names(item) if name}]
    if len(exact) == 1:
        return exact[0]
    candidates = exact or [
        item for item in items if any(key in str(name).casefold() for name in names(item)[1:] if name)
    ]
    if not candidates:
        raise AppError("not_found", f"No {kind} matches '{wanted}'. {hint}", status_code=404)
    listed = ", ".join(f"{names(item)[1]} (id {names(item)[0]})" for item in candidates[:10])
    raise AppError(
        "ambiguous", f"No single {kind} is named exactly '{wanted}'. Did they mean: {listed}?", status_code=409
    )


def as_uuid(value: str) -> uuid.UUID | None:
    try:
        return uuid.UUID(value)
    except ValueError:
        return None


def find_device(ctx: ToolContext, wanted: str) -> Any:
    """By id or name. Raises a list of candidates when it is not clear which."""
    fleet = ctx.services.fleet
    if device_id := as_uuid(wanted):
        return fleet.get_device(**ctx.who, device_id=device_id)
    found = (
        fleet.list_devices(**ctx.who, name=wanted, page_size=10).items
        or fleet.list_devices(**ctx.who, search=wanted, sort="name", order="asc", page_size=100).items
    )
    return choose(
        "device", wanted, found, lambda d: (d.id, d.name, d.hostname, d.serial_number), "Search with list_devices."
    )


def find_group(ctx: ToolContext, wanted: str) -> Any:
    groups = ctx.services.fleet.list_device_groups(**ctx.who)
    return choose("device group", wanted, groups, lambda g: (g.id, g.name, g.slug), "See list_device_groups.")


def find_type(ctx: ToolContext, wanted: str) -> Any:
    types = ctx.services.fleet.list_device_types(**ctx.who)
    return choose("device type", wanted, types, lambda t: (t.id, t.name, t.slug), "See list_device_types.")


def find_rule(ctx: ToolContext, wanted: str) -> Any:
    if rule_id := as_uuid(wanted):
        return ctx.services.rules.get_rule(**ctx.who, rule_id=rule_id)
    rules = ctx.services.rules.list_rules(**ctx.who, limit=500)
    return choose("rule", wanted, rules, lambda r: (r.id, r.name), "See list_rules.")


def find_channels(ctx: ToolContext, wanted: list[str]) -> list[Any]:
    channels = ctx.services.rules.list_integrations(**ctx.who)
    found = [
        choose("notification channel", name, channels, lambda c: (c.id, c.name), "See list_notification_channels.")
        for name in wanted
    ]
    return list({channel.id: channel for channel in found}.values())


def find_team(ctx: ToolContext, wanted: str) -> Any:
    teams = ctx.services.teams.list_teams(**ctx.who)
    return choose("team", wanted, teams, lambda t: (t.id, t.name), "See list_teams.")


def find_token(ctx: ToolContext, wanted: str) -> Any:
    tokens = ctx.services.fleet.list_registration_tokens(**ctx.who)
    return choose("registration token", wanted, tokens, lambda t: (t.id, t.name), "See list_registration_tokens.")


def find_member(ctx: ToolContext, wanted: str) -> Any:
    members = ctx.services.organizations.list_members(**ctx.who)
    return choose("member", wanted, members, lambda m: (m.id, m.email, m.full_name), "See list_members.")
