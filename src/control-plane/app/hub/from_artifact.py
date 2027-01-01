"""An artifact as a MeteorHub app, and a MeteorHub app as an artifact.

The install code (render.py, service.py) reads an app folder: ``app.toml`` and its files. People
make artifacts: containers with an app page (app/artifacts/app_page.py). ``app_files`` writes the
folder from an artifact, ``artifact_parts`` goes the other way for the apps that come with MeteorCloud.

What an artifact has no words for (a USB stick field, a login on the local broker, files filled in
on install, containers that depend on an answer) comes from ``base``, the app's version in the hub:
a new version of such an app keeps those parts, and ``special_parts`` names them.
"""

from __future__ import annotations

import re
import shlex
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.artifacts.app_page import AppPage, AppSetting, AppSettingOption, AppWeb
from app.artifacts.kinds import ArtifactKind
from app.artifacts.models import Artifact
from app.artifacts.stack_bundles import manifest as file_manifest
from app.artifacts.stacks import secret_warnings
from app.hub.catalog import SCHEMA, FormField, HubApp, HubService
from app.hub.render import _toml

DEFAULT_ICON = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 48 48" fill="none" stroke="currentColor" '
    'stroke-width="3" stroke-linejoin="round" stroke-linecap="round">'
    '<path d="M24 5 41 14.5v19L24 43 7 33.5v-19z"/><path d="M7 14.5 24 24l17-9.5M24 24v19"/></svg>\n'
)
_HUB_VERSION = re.compile(r"[0-9][0-9A-Za-z.+_-]*-[0-9]+")
# "${NAME}", "${NAME:-default}", "${NAME-default}", "${NAME:?message}" and "$NAME" of a Compose file.
_REFERENCE = re.compile(r"\$(?:\{([A-Za-z_]\w*)(?:(:?[-?+])([^{}]*))?\}|([A-Za-z_]\w*))")
_NUMBER = r"^-?\d+(\.\d+)?$"
# Names of limits and times, whose number is no secret: MAX_TOKENS, TOKEN_TTL, ACCESS_TOKEN_EXPIRE_MINUTES.
_LIMIT_NAME = re.compile(
    r"(?:^|_)(?:MAX|MIN)_(?:\w+_)?TOKENS$"
    r"|(?:^|_)TOKENS?_(?:TTL|LIMIT|LIFETIME|TIMEOUT|EXPIRY|EXPIRATION|EXPIRES?|DURATION|LENGTH|COUNT)"
    r"(?:_(?:IN|MS|SECONDS|MINUTES|HOURS|DAYS))?$"
)
# Names of switches, whose true or false is none either: USE_TOKEN, TOKEN_AUTH_ENABLED.
_SWITCH_NAME = re.compile(r"(?:^|_)(?:USE|ENABLED?|DISABLED?|REQUIRED?|ALLOW|SKIP|VERIFY|CHECK)(?:_|$)")
_LIMIT_VALUE = re.compile(r"\d+[a-zA-Z]{0,2}")
# The hub form's types that a setting of the app page can stand for.
_TYPES = {
    "text": ("string", ("string",)),
    "number": ("string", ("integer", "number", "string")),
    "switch": ("boolean", ("boolean",)),
    "choice": ("select", ("select",)),
    "password": ("password", ("password",)),
}


class NotReadyError(ValueError):
    """What is missing before the artifact can be shown in MeteorHub, one sentence each."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__(" ".join(problems))
        self.problems = problems


@dataclass
class Listing:
    """What the hub shows about an app and an artifact does not have."""

    category: str = ""
    license: str = ""
    license_text: str = ""
    homepage: str = ""
    # The app's web page asks for a login itself. If not, it gets no web address unless asked for.
    web_login: bool = False


@dataclass
class Parts:
    """What an artifact made from a hub app consists of."""

    spec: dict[str, Any]
    page: AppPage
    files: dict[str, bytes] = field(default_factory=dict)


def slug_of(title: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
    if not re.match(r"[a-z].", slug):
        slug = f"app-{slug}"
    return slug[:40].strip("-")


def hub_version(version: str) -> str | None:
    """``1.4`` is ``1.4-1`` in the hub, whose versions end in a revision; None when it has no number."""
    version = version.strip()
    if re.match(r"v\d", version):
        version = version[1:]
    if not _HUB_VERSION.fullmatch(version):
        version = f"{version}-1"
    return version if _HUB_VERSION.fullmatch(version) and len(version) <= 50 else None


def _ports(entry: str) -> tuple[str, str]:
    """(device port, container port) of "8080:80", "127.0.0.1:8080:80/tcp" or "80"."""
    parts = entry.split("/", 1)[0].rsplit(":", 2)
    return (parts[-2] if len(parts) > 1 else "", parts[-1])


# --------------------------------------------------------------- hub app -> artifact
def artifact_parts(app: HubApp, folder: Path) -> Parts:
    services = []
    for service in app.stack.services:
        special = {"platform_image", "secret_env", "optional_env", "host_devices", "show_if"}
        item = service.model_dump(exclude_none=True, exclude=special)
        item["environment"] = {**service.environment, **{name: "${" + name + "}" for name in service.secret_env}}
        services.append(item)
    files = {entry.path: (folder / entry.source).read_bytes() for entry in app.stack.bundle}
    passwords = [f.name.upper() for f in app.form if f.type == "password" and f.required]
    spec: dict[str, Any] = {
        "project_name": app.project_name,
        "services": services,
        "secret_env": sorted(passwords),
        "files": file_manifest(files),
    }
    if app.stack.health_check is not None:
        spec["health_check"] = app.stack.health_check.model_dump()
    web = None
    if app.web is not None:
        ports = next(s.ports for s in app.stack.services if s.name == app.web.service)
        inside = next((inner for outer, inner in map(_ports, ports) if outer == str(app.web.port)), str(app.web.port))
        web = AppWeb(port=int(inside), service=app.web.service)
    page = AppPage(
        summary=app.summary,
        readme=(folder / "README.md").read_text(encoding="utf-8"),
        icon=(folder / "icon.svg").read_text(encoding="utf-8"),
        web=web,
        settings=[_setting(f) for f in app.form if f.type != "table"],
    )
    return Parts(spec=spec, page=page, files=files)


def _setting(f: FormField) -> AppSetting:
    default = None if f.default is None else str(f.default).lower() if f.type == "boolean" else str(f.default)
    kinds = {"string": "text", "integer": "number", "boolean": "switch", "select": "choice"}
    return AppSetting(
        name=f.name.upper() if f.type == "password" else f.name,
        label=f.label,
        type=kinds.get(f.type, f.type),
        help=f.help,
        required=f.required,
        default=default,
        options=[AppSettingOption(value=o.value, label=o.label) for o in f.options],
    )


def special_parts(app: HubApp) -> list[str]:
    """The parts of an app that its artifact cannot show or change, one line each."""
    lines = []
    for service in app.stack.services:
        for device in service.host_devices:
            asked = app.field(device.field)
            lines.append(
                f"“{asked.label if asked else device.field}” is a device of the host (such as a USB stick), "
                f"which {service.name} gets as {device.target}."
            )
        if service.platform_image:
            lines.append(f"{service.name} runs an image that is built with MeteorCloud.")
        if service.show_if:
            lines.append(f"{service.name} runs only with {_answers(app, service.show_if)}.")
    for f in app.form:
        if f.type == "table":
            lines.append(f"“{f.label}” is a table people fill in when they install.")
        elif f.show_if:
            lines.append(f"“{f.label}” is asked only with {_answers(app, f.show_if)}.")
    for entry in sorted(app.stack.bundle, key=lambda entry: entry.path):
        if entry.template:
            lines.append(f"The answers of the install form are written into {entry.path}.")
        if entry.show_if:
            lines.append(f"{entry.path} is used only with {_answers(app, entry.show_if)}.")
    if app.local_bus is not None:
        lines.append(f"It has its own login on the device’s local broker: {app.local_bus.user}.")
    if app.requires.apps:
        lines.append(f"It is installed together with {', '.join(app.requires.apps)}.")
    if app.data is not None:
        lines.append(f"The bridge sends its data to the cloud (profile {app.data.profile}).")
    if app.variants:
        lines.append(f"It has other builds for some devices: {', '.join(v.key for v in app.variants)}.")
    return lines


def _answers(app: HubApp, show_if: dict[str, str]) -> str:
    said = []
    for name, value in show_if.items():
        asked = app.field(name)
        label = next((o.label for o in asked.options if o.value == value), "") if asked else ""
        said.append(f"“{asked.label if asked else name}” set to “{label or value}”")
    return " and ".join(said)


# --------------------------------------------------------------- artifact -> hub app
def app_files(
    artifact: Artifact,
    page: AppPage,
    files: dict[str, bytes],
    listing: Listing,
    *,
    slug: str,
    base: HubApp | None,
    architectures: list[str],
    device_types: list[str],
    image: Callable[[str, str | None], tuple[str, str | None]] = lambda name, digest: (name, digest),
) -> dict[str, bytes]:
    """The app folder of an artifact. NotReadyError lists everything that is missing.

    ``image`` gives the name and digest devices pull for an image and its digest.
    """
    problems = missing_parts(artifact, page, listing)
    services = _services(artifact, problems)
    version = hub_version(artifact.version)
    if version is None:
        problems.append(f"Give the version a number, such as 1.0: {artifact.version} has none.")
    _check_secrets(services, artifact, base, problems)
    form, answers, passwords = _form(page, artifact.spec or {}, base, problems)
    before = {service.name: service for service in base.stack.services} if base is not None else {}
    fixed = (artifact.spec or {}).get("env") or {}
    # Given to a container under their own name; another one may use the value inside a longer text.
    given = {
        name
        for service in services
        for name, value in (service.get("environment") or {}).items()
        if name in passwords and value.strip() == "${" + name + "}"
    }
    _inline_defaults(services, answers, {item["name"]: item for item in form}, problems)
    out_services = []
    for service in services:
        old = before.get(service["name"])
        out = _service(service, old, answers, passwords, given, fixed, problems)
        if artifact.kind == ArtifactKind.DOCKER:
            _single_container(out, old, page, answers, passwords)
        if not out.get("platform_image"):
            out["image"], digest = image(out["image"], out.pop("image_digest", None))
            if digest:
                out["image_digest"] = digest
        out_services.append(out)
    web = _web(page, artifact.name, services, base, listing, problems)
    if problems:
        raise NotReadyError(list(dict.fromkeys(problems)))

    old_files = {entry.path: entry for entry in base.stack.bundle} if base is not None else {}
    bundle = []
    for path in sorted(files):
        old_file = old_files.get(path)
        entry: dict[str, Any] = {"path": path, "source": f"files/{path}"}
        if old_file is not None and old_file.template:
            entry["template"] = True
        if old_file is not None and old_file.show_if:
            entry["show_if"] = old_file.show_if
        bundle.append(entry)
    document = _kept(base) if base is not None else {"maturity": "stable", "stack": {}}
    memory = _memory(services)
    needs = dict(document.get("requires") or {})
    if base is None or memory != _memory([service.model_dump() for service in base.stack.services]):
        needs["memory_mb"] = memory or None
    document |= {
        "schema": SCHEMA,
        "slug": slug,
        "title": artifact.name,
        "summary": page.summary,
        "version": version,
        "categories": _categories(base, listing.category),
        "license": {**document.get("license", {}), "spdx": listing.license, "file": "LICENSE.md"},
        "homepage": listing.homepage,
        "architectures": architectures,
        "device_types": device_types,
        "form": form,
        "requires": needs,
        "stack": {**document["stack"], "services": out_services, "bundle": bundle},
    }
    document.pop("web", None)
    if web is not None:
        document["web"] = web
    document["stack"]["health_check"] = (artifact.spec or {}).get("health_check")
    # Every value on one line is TOML: strings as JSON, lists as arrays, tables inline.
    manifest = "".join(f"{key} = {_toml(value)}\n" for key, value in _set_only(document).items())
    text = listing.license_text.strip() or f"License: {listing.license}. {listing.homepage}".strip()
    return {
        "app.toml": manifest.encode(),
        "README.md": page.readme.encode(),
        "LICENSE.md": f"{text}\n".encode(),
        "icon.svg": (page.icon or DEFAULT_ICON).encode(),
        **{f"files/{path}": data for path, data in files.items()},
    }


def _memory(services: list[dict[str, Any]]) -> int:
    return sum((service.get("resources") or {}).get("memory_mb") or 0 for service in services)


def _set_only(value: Any) -> Any:
    """Without what is not set, which TOML has no word for."""
    if isinstance(value, dict):
        return {key: _set_only(item) for key, item in value.items() if item is not None}
    return [_set_only(item) for item in value] if isinstance(value, list) else value


def missing_parts(artifact: Artifact, page: AppPage, listing: Listing | None = None) -> list[str]:
    """What the artifact lacks, known without asking a registry."""
    problems = []
    if artifact.kind not in (ArtifactKind.DOCKER, ArtifactKind.DOCKER_COMPOSE):
        return ["MeteorHub installs containers only."]
    if not page.readme.strip():
        problems.append("Add a README.")
    if len(page.summary) < 10:
        problems.append("Add a summary of at least 10 characters.")
    if len(artifact.name) > 80 or len(artifact.name) < 2:
        problems.append("The app's name must have 2 to 80 characters.")
    if artifact.kind == ArtifactKind.DOCKER_COMPOSE and not (artifact.spec or {}).get("services"):
        problems.append("Its Compose file was uploaded as it is. Make a new version in the form.")
    if (artifact.spec or {}).get("meteorcloud"):
        problems.append("It sends data as an application that only this organization has.")
    if listing is not None:
        if not re.fullmatch(r"[a-z][a-z0-9-]{1,30}", listing.category):
            problems.append("Pick a category.")
        if len(listing.license.strip()) < 2:
            problems.append("Say which license the app has.")
        if not re.fullmatch(r"(https://\S+)?", listing.homepage):
            problems.append("The home page must be an https:// address.")
    return problems


def _services(artifact: Artifact, problems: list[str]) -> list[dict[str, Any]]:
    """The containers as a stack has them; a single container is a stack of one."""
    spec = artifact.spec or {}
    if artifact.kind != ArtifactKind.DOCKER:
        return [dict(service) for service in spec.get("services") or []]
    image = (artifact.image_ref or spec.get("image") or "").split("@", 1)[0]
    if not image:
        problems.append("Its image was uploaded as a file. Push it to a registry, so every device can download it.")
        return []
    service: dict[str, Any] = {
        "name": slug_of(artifact.name),
        "image": image,
        "environment": {name: value.replace("$", "$$") for name, value in (spec.get("env") or {}).items()},
    }
    if artifact.image_digest or spec.get("image_digest"):
        service["image_digest"] = artifact.image_digest or spec["image_digest"]
    if spec.get("command"):
        try:
            # Compose would fill a "$NAME" in, the container's own shell should.
            service["command"] = [part.replace("$", "$$") for part in shlex.split(spec["command"])]
        except ValueError:
            problems.append("The command has an open quote.")
    if spec.get("restart") in ("no", "always", "on-failure", "unless-stopped"):
        service["restart"] = spec["restart"]
    for name in ("ports", "volumes", "resources", "devices", "binds", "privileged"):
        if spec.get(name):
            service[name] = spec[name]
    return [service]


def _check_secrets(
    services: list[dict[str, Any]], artifact: Artifact, base: HubApp | None, problems: list[str]
) -> None:
    before = base.stack.services if base is not None else []
    known = {(old.name, name): value for old in before for name, value in old.environment.items()}
    env = {} if artifact.kind == ArtifactKind.DOCKER else (artifact.spec or {}).get("env") or {}
    for warning in secret_warnings({"env": env, "services": services}):
        name = (warning.field or "").rpartition(".")[2]
        value = next((s["environment"].get(name) for s in services if s["name"] == warning.service), None)
        if value in ("true", "false") and _SWITCH_NAME.search(name.upper()):
            continue
        if value is not None and _LIMIT_VALUE.fullmatch(value) and _LIMIT_NAME.search(name.upper()):
            continue
        if value is None or known.get((warning.service, name)) != value:
            problems.append(f"{name} looks like a password everyone could read. Make it a setting of type password.")


def _form(
    page: AppPage, spec: dict[str, Any], base: HubApp | None, problems: list[str]
) -> tuple[list[dict[str, Any]], dict[str, str], set[str]]:
    """The install form, the field that answers each ${NAME}, and the names that are secrets."""
    before = {f.name: f for f in base.form} if base is not None else {}
    fields: dict[str, dict[str, Any]] = {}
    answers: dict[str, str] = {}
    passwords = {base.local_bus.password_env} if base is not None and base.local_bus is not None else set()
    for setting in page.settings:
        name = setting.name.lower()
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,40}", name) or name.startswith("hub_"):
            problems.append(f"{setting.name}: a setting's name starts with a letter and has at most 41 characters.")
            continue
        if name in fields:
            problems.append(f"{setting.name} is there twice, in capitals and in small letters.")
            continue
        old = before.get(name)
        new_type, same = _TYPES[setting.type]
        kept = old.model_dump(exclude_defaults=True) if old is not None and old.type in same else {"type": new_type}
        default = setting.default if setting.default is not None else (spec.get("env") or {}).get(setting.name)
        kept |= {"name": name, "label": setting.label, "help": setting.help, "required": setting.required}
        kept.pop("default", None)
        if setting.type == "password":
            passwords.add(setting.name)
            if setting.name != setting.name.upper():
                problems.append(f"{setting.name}: write the name of a password in capitals.")
        else:
            answers[setting.name] = name
            if default is not None:
                kept["default"] = _default(kept["type"], default)
        if setting.type == "number" and kept["type"] == "string":
            kept.setdefault("pattern", _NUMBER)
        if setting.type == "text" and not kept.get("max_length"):
            kept["max_length"] = 1024
        if setting.type == "choice":
            kept["options"] = [{"value": o.value, "label": o.label} for o in setting.options]
        fields[name] = kept
    # In the order the app had, with its tables; new ones last.
    order = [f.name for f in (base.form if base else []) if f.name in fields or f.type == "table"]
    form = [fields.pop(name) if name in fields else before[name].model_dump(exclude_defaults=True) for name in order]
    return form + list(fields.values()), answers, passwords


def _default(kind: str, text: str) -> Any:
    try:
        return {"integer": int, "number": float, "boolean": lambda value: value == "true"}.get(kind, str)(text)
    except ValueError:
        return text  # the full check says what is wrong


def _service(
    service: dict[str, Any],
    old: HubService | None,
    answers: dict[str, str],
    passwords: set[str],
    given: set[str],
    fixed: dict[str, str],
    problems: list[str],
) -> dict[str, Any]:
    out = {**service, "environment": {}}
    secrets: set[str] = set()

    def fill(match: re.Match[str]) -> str:
        name = match.group(1) or match.group(4)
        operator, text = match.group(2) or "", match.group(3)
        if "+" in operator and (name in passwords or name in answers):
            problems.append(
                f"{service['name']} uses {match.group(0)}. MeteorHub cannot fill in {operator}: use ${{{name}}}."
            )
            return ""
        if name in passwords:
            _refuse_fallback(service["name"], match, problems)
            if name not in given:
                secrets.add(name)  # the install knows a password by the container that gets it
            return "${" + name + "}"
        if name in answers:
            return "${" + answers[name] + "}"
        if name.startswith("hub_") and old is not None:
            return match.group(0)
        if name in fixed:
            return _filled(match, fixed[name])
        if "-" in operator:
            return text
        problems.append(f"{service['name']} uses ${{{name}}}, which is no setting. Add it to the settings.")
        return ""

    for name, value in (service.get("environment") or {}).items():
        # "$$" is a plain "$" and starts no reference.
        text = "$$".join(_REFERENCE.sub(fill, part) for part in value.split("$$"))
        if name in passwords and text == "${" + name + "}":
            secrets.add(name)
        else:
            out["environment"][name] = text
    if secrets:
        out["secret_env"] = sorted(secrets)
    for name, value in out.items():
        if name not in ("environment", "secret_env"):
            out[name] = _outside_environment(service["name"], name, value, answers, passwords, fixed, problems)
    if old is not None:
        if old.host_devices:
            out["host_devices"] = [device.model_dump() for device in old.host_devices]
        if old.show_if:
            out["show_if"] = old.show_if
        kept = [name for name in old.optional_env if name in out["environment"]]
        if kept:
            out["optional_env"] = kept
        if old.platform_image and service["image"].removesuffix(":latest") == old.image:
            out["platform_image"], out["image"] = True, old.image
            out.pop("image_digest", None)
    return out


def _outside_environment(
    service: str,
    where: str,
    value: Any,
    answers: dict[str, str],
    passwords: set[str],
    fixed: dict[str, str],
    problems: list[str],
) -> Any:
    """Commands, ports and the like, with the app's own values. MeteorHub fills in settings in variables only."""
    if isinstance(value, dict):
        return {
            k: _outside_environment(service, where, v, answers, passwords, fixed, problems) for k, v in value.items()
        }
    if isinstance(value, list):
        return [_outside_environment(service, where, item, answers, passwords, fixed, problems) for item in value]
    if not isinstance(value, str):
        return value

    def fill(match: re.Match[str]) -> str:
        name = match.group(1) or match.group(4)
        if name in passwords:
            _refuse_fallback(service, match, problems)
            return match.group(0)  # Compose fills it in on the device
        if name in fixed and name not in answers:
            return _filled(match, fixed[name])
        if name in answers:
            problems.append(
                f"{service} uses the setting {name} in its {where}. MeteorHub fills in settings only in a container's "
                "environment: use the variable there."
            )
        return match.group(0)  # Compose's own default

    return "$$".join(_REFERENCE.sub(fill, part) for part in value.split("$$"))


def _refuse_fallback(service: str, match: re.Match[str], problems: list[str]) -> None:
    """A password left empty would be this one on every device."""
    if "-" in (match.group(2) or "") and match.group(3):
        name = match.group(1)
        problems.append(f"{service} has a fallback for the password {name} that everyone could read.")


def _filled(match: re.Match[str], value: str) -> str:
    """A reference with a value that is known already, as Compose reads it."""
    operator, text = match.group(2) or "", match.group(3)
    there = bool(value) or not operator.startswith(":")
    if "+" in operator:
        return text if there else ""
    if "-" in operator and not there:
        return text
    return value.replace("$", "$$")


def _inline_defaults(
    services: list[dict[str, Any]], answers: dict[str, str], fields: dict[str, dict[str, Any]], problems: list[str]
) -> None:
    """A setting used as "${HOST:-db}" has the default db, if the page gives none.

    One default is filled in everywhere, so uses that would differ while it is empty are refused.
    One used as "${HOST:?message}" must be answered.
    """
    found: dict[str, str] = {}
    plain: set[str] = set()
    for value in (value for service in services for value in (service.get("environment") or {}).values()):
        for match in (match for part in value.split("$$") for match in _REFERENCE.finditer(part)):
            name, text = match.group(1) or "", match.group(3)
            name = name or match.group(4)
            if "?" in (match.group(2) or ""):
                asked = fields.get(answers.get(name, name.lower()))
                if asked is not None and (name in answers or asked["type"] == "password"):
                    asked["required"] = True
            if name not in answers:
                continue
            if match.group(2) not in (":-", "-") or not text:
                plain.add(name)
                continue
            asked = fields[answers[name]]
            if "default" not in asked:
                asked["default"], found[name] = _default(asked["type"], text), text
            elif found.get(name, text) != text:
                problems.append(
                    f"{name} has different fallbacks ({found[name]} and {text}), and a setting has one default. "
                    "Give it a default on the page, or use two settings."
                )
    for name in sorted(plain & found.keys()):
        if not fields[answers[name]]["required"]:
            problems.append(
                f"{name} is used with the fallback {found[name]} and without one, and a setting has one default. "
                "Give it a default on the page, or use two settings."
            )


def _single_container(
    out: dict[str, Any], old: HubService | None, page: AppPage, answers: dict[str, str], passwords: set[str]
) -> None:
    """A setting of a single container is an environment variable of it."""
    environment = out["environment"]
    for name, field_name in answers.items():
        environment[name] = "${" + field_name + "}"
    for name in passwords:
        environment.pop(name, None)
    if passwords:
        out["secret_env"] = sorted({*out.get("secret_env", []), *passwords})
    # Not answered: the image's own default counts.
    optional = [s.name for s in page.settings if s.name in answers and not s.required and s.name in environment]
    if optional:
        out["optional_env"] = sorted(optional)


def _web(
    page: AppPage,
    title: str,
    services: list[dict[str, Any]],
    base: HubApp | None,
    listing: Listing,
    problems: list[str],
) -> dict[str, Any] | None:
    if page.web is None or not services:
        return None
    service = next((s for s in services if s["name"] == page.web.service), services[0])
    port = page.web.port
    if service.get("network_mode") != "host":
        outside = [outer for outer, inner in map(_ports, service.get("ports") or []) if inner == str(port)]
        found = next((int(outer) for outer in outside if outer.isdigit()), None)
        if found is None:
            problems.append(f"Publish port {port} of the web page on the device, for example {port}:{port}.")
            return None
        port = found
    old = base.web if base is not None else None
    web: dict[str, Any] = {"service": service["name"], "port": port, "label": old.label if old else f"Open {title}"}
    if listing.web_login:
        web |= {"login": "app", "default_off": bool(old and old.login == "app" and old.default_off)}
    else:
        web |= {"login": "none", "default_off": True}
    return web


def _categories(base: HubApp | None, category: str) -> list[str]:
    others = [name for name in base.categories[1:] if name != category] if base is not None else []
    return [category, *others]


def _kept(base: HubApp) -> dict[str, Any]:
    return base.model_dump(by_alias=True, exclude_defaults=True, exclude_none=True)


def listing_of(app: HubApp, folder: Path) -> Listing:
    return Listing(
        category=app.categories[0],
        license=app.license.spdx,
        license_text=(folder / app.license.file).read_text(encoding="utf-8"),
        homepage=app.homepage,
        web_login=app.web is not None and app.web.login == "app",
    )
