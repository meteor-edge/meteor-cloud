"""The app page of an artifact version: README, icon, summary, labelled settings and web page port.

It explains the app and labels its settings. It is not content: it can change at any time, and a
new version starts with the page of the version before it. A setting is an environment variable of
a container, or a ``${NAME}`` of a stack, with a label the Deploy form asks for.
"""

from __future__ import annotations

import json
import re
import uuid
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.artifacts.kinds import ArtifactKind
from app.artifacts.models import Artifact
from app.core.exceptions import ValidationAppError

README_FILE = "README.md"
ICON_FILE = "icon.svg"
MAX_README_BYTES = 100_000
MAX_ICON_BYTES = 50 * 1024
_NUMBER = re.compile(r"-?\d+(\.\d+)?")


def is_plain_svg(data: bytes) -> bool:
    """Whether the bytes are a small SVG without scripts (the console draws it as an image)."""
    return len(data) <= MAX_ICON_BYTES and b"<svg" in data[:2048] and b"<script" not in data.lower()


def _no_nul(value: str) -> str:
    # PostgreSQL cannot store it; a UTF-16 file read as UTF-8 is full of them.
    if "\x00" in value:
        raise ValueError("The text has NUL characters: save the file as UTF-8")
    return value


Text = Annotated[str, AfterValidator(_no_nul)]


class AppSettingOption(BaseModel):
    model_config = ConfigDict(extra="forbid")

    value: Text = Field(max_length=200)
    label: Text = Field(default="", max_length=120)


class AppSetting(BaseModel):
    """One question of the Deploy form; the answer is the value of ``name``."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]*$", max_length=100)
    label: Text = Field(min_length=1, max_length=120)
    # switch answers "true" or "false"; password is stored encrypted, as a secret of the Deploy.
    type: Literal["text", "number", "switch", "choice", "password"] = "text"
    help: Text = Field(default="", max_length=500)
    required: bool = False
    # Used by a Deploy that gives no value, before a value the artifact's own env has.
    default: Text | None = Field(default=None, max_length=2000)
    options: list[AppSettingOption] = Field(default_factory=list, max_length=50)

    @field_validator("default")
    @classmethod
    def _empty_is_none(cls, value: str | None) -> str | None:
        # As in the Deploy form, where an emptied setting is left out.
        return value or None

    @model_validator(mode="after")
    def _type_fits(self) -> AppSetting:
        if (self.type == "choice") != bool(self.options):
            raise ValueError(f"{self.name}: a choice needs options, and only a choice has them")
        if self.default is None:
            return self
        if self.type == "password":
            raise ValueError(f"{self.name}: a password has no default, everyone could read it")
        if self.type == "switch" and self.default not in ("true", "false"):
            raise ValueError(f'{self.name}: the default of a switch is "true" or "false"')
        if self.type == "number" and not _NUMBER.fullmatch(self.default):
            raise ValueError(f"{self.name}: the default is not a number")
        if self.type == "choice" and self.default not in {option.value for option in self.options}:
            raise ValueError(f"{self.name}: the default is not one of the options")
        return self


class AppWeb(BaseModel):
    """The port of the app's web page: the port inside the container, and of which service in a stack."""

    model_config = ConfigDict(extra="forbid")

    port: int = Field(ge=1, le=65535)
    service: Text | None = Field(default=None, max_length=63)


class AppPage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    summary: Text = Field(default="", max_length=200)
    readme: Text = ""
    # An SVG file's text.
    icon: Text | None = None
    web: AppWeb | None = None
    settings: list[AppSetting] = Field(default_factory=list, max_length=50)

    @field_validator("summary")
    @classmethod
    def _one_line(cls, value: str) -> str:
        return " ".join(value.split())

    @field_validator("readme")
    @classmethod
    def _readme_size(cls, value: str) -> str:
        if len(value.encode()) > MAX_README_BYTES:
            raise ValueError(f"The README has at most {MAX_README_BYTES // 1000} KB")
        return value

    @field_validator("icon")
    @classmethod
    def _icon_is_svg(cls, value: str | None) -> str | None:
        if value and not is_plain_svg(value.encode()):
            raise ValueError(f"The icon must be an SVG under {MAX_ICON_BYTES // 1024} KB without scripts")
        return value or None

    @field_validator("settings")
    @classmethod
    def _names_once(cls, value: list[AppSetting]) -> list[AppSetting]:
        names = [setting.name for setting in value]
        twice = sorted({name for name in names if names.count(name) > 1})
        if twice:
            raise ValueError(f"{', '.join(twice)} is listed twice")
        return value

    def stored(self) -> dict[str, Any] | None:
        """What the row keeps: null for an empty page."""
        return self.model_dump(mode="json", exclude_defaults=True) or None


def read_page(artifact: Artifact) -> AppPage:
    return AppPage.model_validate(artifact.app_page or {})


def setting_defaults(artifact: Artifact) -> dict[str, str]:
    """The values a Deploy starts with, by variable."""
    settings = (artifact.app_page or {}).get("settings") or []
    return {setting["name"]: setting["default"] for setting in settings if setting.get("default")}


def required_secrets(artifact: Artifact) -> list[str]:
    """The secrets a Deploy must give: those a stack names, and the page's word on its passwords."""
    settings = (artifact.app_page or {}).get("settings") or []
    passwords = {item["name"]: bool(item.get("required")) for item in settings if item.get("type") == "password"}
    # A container only lists its secrets: one without a value is left out.
    named = (artifact.spec or {}).get("secret_env") or [] if artifact.kind == ArtifactKind.DOCKER_COMPOSE else []
    names = {*named, *passwords}
    return sorted(name for name in names if passwords.get(name, True))


def previous_page(session: Session, organization_id: uuid.UUID, kind: ArtifactKind, name: str) -> AppPage:
    """The page of the newest version with this kind and name; an empty one when there is none."""
    stored = session.scalar(
        select(Artifact.app_page)
        .where(
            Artifact.organization_id == organization_id,
            Artifact.kind == kind,
            func.lower(Artifact.name) == name.lower(),
            Artifact.hub_app.is_(None),
        )
        .order_by(Artifact.created_at.desc())
        .limit(1)
    )
    return AppPage.model_validate(stored or {})


def carried_page(
    session: Session, organization_id: uuid.UUID, kind: ArtifactKind, name: str, spec: dict[str, Any] | None
) -> dict[str, Any] | None:
    """What a new version starts with: the page of the newest version, as far as it fits the spec."""
    return fit_page(previous_page(session, organization_id, kind, name), kind, spec)[0].stored()


def _setting_problem(setting: AppSetting, spec: dict[str, Any], services: str | None) -> str | None:
    name = setting.name
    if services is not None and not re.search(rf"(?<!\$)\$(\{{{name}[}}:?+-]|{name}(?![A-Za-z0-9_]))", services):
        return f"{name}: no service uses ${{{name}}}, so this setting would do nothing."
    if setting.type == "password" and name in (spec.get("env") or {}):
        return f"{name}: a password cannot have a value in the app itself. Remove the value first."
    if setting.type != "password" and name in (spec.get("secret_env") or []):
        return f"{name} is a secret of this app: make it a password."
    return None


def fit_page(
    page: AppPage, kind: ArtifactKind, spec: dict[str, Any] | None, *, hub: bool = False
) -> tuple[AppPage, list[str]]:
    """The page without what does not fit this kind and spec, and why each part was left out.

    ``hub``: a version of a MeteorHub app, whose install also writes settings into files.
    """
    if not page.settings and page.web is None:
        return page, []
    if kind not in (ArtifactKind.DOCKER, ArtifactKind.DOCKER_COMPOSE):
        return page.model_copy(update={"settings": [], "web": None}), [
            "Only containers and stacks have settings and a web page."
        ]
    spec = spec or {}
    # An uploaded Compose file has no services here: its ${NAME}s are not known.
    declared = spec.get("services") if kind == ArtifactKind.DOCKER_COMPOSE else None
    services = json.dumps(declared) if declared and not hub else None
    problems: list[str] = []
    settings = []
    for setting in page.settings:
        problem = _setting_problem(setting, spec, services)
        if problem:
            problems.append(problem)
        else:
            settings.append(setting)
    web = page.web
    if web is not None:
        names = [str(service.get("name")) for service in declared or []]
        if web.service is None and len(names) == 1:
            web = AppWeb(port=web.port, service=names[0])
        elif kind == ArtifactKind.DOCKER and web.service is not None:
            web = AppWeb(port=web.port)
        elif names and web.service not in names:
            problems.append(f"Web page: name the service it belongs to ({', '.join(names)}).")
            web = None
    return page.model_copy(update={"settings": settings, "web": web}), problems


def require_fit(page: AppPage, kind: ArtifactKind, spec: dict[str, Any] | None, *, hub: bool = False) -> AppPage:
    """The page for this kind and spec; ValidationAppError (422) when a part of it does not fit."""
    fitted, problems = fit_page(page, kind, spec, hub=hub)
    if problems:
        raise ValidationAppError("invalid_app_page", " ".join(problems))
    return fitted


def page_from_files(files: dict[str, bytes]) -> tuple[dict[str, str], list[str]]:
    """README.md and icon.svg of an uploaded folder as page fields, and why one was not used."""
    fields: dict[str, str] = {}
    problems: list[str] = []
    readme = files.get(README_FILE)
    if readme is not None:
        try:
            fields["readme"] = AppPage(readme=readme.decode("utf-8")).readme
        except ValueError:
            problems.append(f"{README_FILE} is not text under {MAX_README_BYTES // 1000} KB, so it is not shown.")
    icon = files.get(ICON_FILE)
    if icon is not None:
        try:
            fields["icon"] = AppPage(icon=icon.decode("utf-8")).icon or ""
        except ValueError:
            problems.append(
                f"{ICON_FILE} is not an SVG under {MAX_ICON_BYTES // 1024} KB without scripts, so it is not shown."
            )
    return fields, problems
