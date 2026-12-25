"""An app folder written from a short form: one image, its page, its data. Checked and published
like any other app, and open to editing first."""

from __future__ import annotations

import json
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.artifacts.image_digest import DigestResolutionError, parse_reference
from app.hub.catalog import CatalogError

_ICON = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 48 48" fill="none" stroke="currentColor" '
    'stroke-width="3" stroke-linejoin="round" stroke-linecap="round">'
    '<path d="M24 5 41 14.5v19L24 43 7 33.5v-19z"/><path d="M7 14.5 24 24l17-9.5M24 24v19"/></svg>\n'
)


class DraftVariable(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")
    value: str = Field(max_length=4000)


class HubAppDraft(BaseModel):
    """The form for a new app."""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=2, max_length=80)
    summary: str = Field(min_length=10, max_length=200)
    category: str = Field(default="other", pattern=r"^[a-z][a-z0-9-]{1,30}$")
    homepage: str = Field(pattern=r"^https://\S+$", max_length=300)
    license: str = Field(default="Proprietary", min_length=2, max_length=64)
    image: str = Field(min_length=1, max_length=400)
    # What the image is built for.
    architectures: list[Literal["amd64", "arm64", "armv7"]] = Field(default=["amd64", "arm64"], min_length=1)
    # The web page's port in the container, and the device's port it gets.
    web_port: int | None = Field(default=None, ge=1, le=65535)
    device_port: int | None = Field(default=None, ge=1, le=65535)
    # Off: the page has no login of its own, so no web address is given unless asked for.
    web_login: bool = True
    # Folders in the container that keep their data across updates.
    data_folders: list[str] = Field(default_factory=list, max_length=10)
    environment: list[DraftVariable] = Field(default_factory=list, max_length=50)
    memory_mb: int = Field(default=256, ge=16, le=65536)

    @field_validator("data_folders")
    @classmethod
    def _folders(cls, value: list[str]) -> list[str]:
        for folder in value:
            if not re.fullmatch(r"/[A-Za-z0-9._/-]+", folder) or ".." in folder.split("/"):
                raise ValueError(f"{folder!r} is not a folder in the container such as /data")
        return value


def _text(value: object) -> str:
    """A TOML value: JSON's strings, numbers and lists of them are TOML too."""
    return json.dumps(value, ensure_ascii=False).replace("\x7f", "\\u007f")


def slug_of(title: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
    if not re.match(r"[a-z].", slug):
        slug = f"app-{slug}"
    return slug[:40].strip("-")


def draft_files(draft: HubAppDraft) -> dict[str, bytes]:
    try:
        reference = parse_reference(draft.image)
    except DigestResolutionError as exc:
        raise CatalogError(str(exc)) from exc
    slug = slug_of(draft.title)
    number = re.search(r"[0-9][0-9A-Za-z._]*", reference.tag)
    lines = [
        "schema = 1",
        f"slug = {_text(slug)}",
        f"title = {_text(draft.title)}",
        f"summary = {_text(draft.summary)}",
        f"categories = [{_text(draft.category)}]",
        "# Raise it for every new version: the part after the dash is your own revision.",
        f"version = {_text((number.group(0) if number else '1.0') + '-1')}",
        'maturity = "beta"',
        f'license = {{ spdx = {_text(draft.license)}, file = "LICENSE.md" }}',
        f"homepage = {_text(draft.homepage)}",
        f"architectures = {_text(draft.architectures)}",
        f"requires = {{ memory_mb = {draft.memory_mb} }}",
    ]
    port = draft.device_port or draft.web_port
    if draft.web_port:
        login = 'login = "app"' if draft.web_login else 'login = "none", default_off = true'
        label = _text(f"Open {draft.title}")
        lines.append(f"web = {{ service = {_text(slug)}, port = {port}, label = {label}, {login} }}")
    lines += [
        "",
        "[stack]",
        "health_check = { timeout_seconds = 180, stable_seconds = 30, rollback = true }",
        "",
        "[[stack.services]]",
        f"name = {_text(slug)}",
        f"image = {_text(draft.image.split('@', 1)[0].strip())}",
    ]
    if reference.digest:
        lines.append(f"image_digest = {_text(reference.digest)}")
    if draft.web_port:
        lines.append(f"ports = [{_text(f'{port}:{draft.web_port}')}]")
    if draft.data_folders:
        volumes = [f"{slug}-data{'' if i == 0 else i + 1}:{folder}" for i, folder in enumerate(draft.data_folders)]
        lines.append(f"volumes = {_text(volumes)}")
    lines.append(f"resources = {{ memory_mb = {draft.memory_mb} }}")
    if draft.environment:
        # "$" doubled: Compose must not expand it.
        lines += ["", "[stack.services.environment]"]
        lines += [f"{variable.name} = {_text(variable.value.replace('$', '$$'))}" for variable in draft.environment]
    readme = f"# {draft.title}\n\n{draft.summary}\n\nMore at {draft.homepage}\n"
    return {
        "app.toml": ("\n".join(lines) + "\n").encode(),
        "README.md": readme.encode(),
        "LICENSE.md": f"License: {draft.license}. See {draft.homepage}\n".encode(),
        "icon.svg": _ICON.encode(),
    }
