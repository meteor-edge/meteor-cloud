"""Render a MeteorHub app into a ``docker_compose`` stack.

The result is what an uploaded stack bundle would be: a Compose file, the files next to it
and a spec the existing artifact and deploy code checks (``DockerComposeSpec``). Values of
the install form fill ``${field}`` in the app's templates and service environment; each file
type has its own encoder, so a value can never break out of its place in the file. Password
fields and the local broker password are Deploy secrets (``${NAME}`` filled in on the
device), never file content.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.artifacts.kinds import DockerComposeSpec, HealthCheck, check_devices
from app.artifacts.stack_bundles import manifest
from app.artifacts.stacks import compose_document, to_yaml
from app.hub.catalog import LOCAL_BUS_NETWORK, PLATFORM_PREFIX, FormField, HubApp, Variant, app_folder

# For an app whose app.toml has no health_check: up within 3 minutes, then 30 s without a break.
DEFAULT_HEALTH_CHECK = HealthCheck(timeout_seconds=180, stable_seconds=30, rollback=True)

# What bcrypt reads of a password.
BCRYPT_BYTES = 72
_PLACEHOLDER = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


class FormError(ValueError):
    """A value of the install form is not valid. ``field`` names it for the form."""

    def __init__(self, field_name: str, message: str) -> None:
        super().__init__(f"{field_name}: {message}")
        self.field = field_name
        self.message = message


@dataclass
class RenderedStack:
    spec: dict[str, Any]
    compose: str
    files: dict[str, bytes]
    # Deploy secrets by environment name (form passwords, the local broker password).
    secrets: dict[str, str]
    # As the templates get them: table columns under their "key", so not for another render.
    values: dict[str, Any]
    # As the form gives them, defaults filled in, without passwords: settings and updates start here.
    form_values: dict[str, Any]
    variant: str | None = None
    warnings: list[str] = field(default_factory=list)


def visible(show_if: dict[str, str], selects: dict[str, Any]) -> bool:
    """Whether a field, file or service applies, given the chosen select values."""
    return all(selects.get(name) == wanted for name, wanted in show_if.items())


def selected(app: HubApp, raw: dict[str, Any]) -> dict[str, Any]:
    """The value of every select, which show_if looks at. A hidden one counts as its default: it is
    not kept with the app, so the next update would see the default too."""
    selects = {f.name: f for f in app.form if f.type == "select"}
    chosen: dict[str, Any] = {}

    def resolve(f: FormField) -> None:
        if f.name in chosen:
            return
        chosen[f.name] = f.default  # also ends a circle of show_if, in an app published before it was refused
        for name in f.show_if:
            resolve(selects[name])
        if visible(f.show_if, chosen):
            chosen[f.name] = raw.get(f.name) or f.default

    for f in selects.values():
        resolve(f)
    return chosen


def _number(field_name: str, raw: Any, *, integer: bool, low: float | None, high: float | None) -> int | float:
    if isinstance(raw, bool):
        raise FormError(field_name, "must be a number")
    try:
        value = int(raw) if integer and not isinstance(raw, float) else float(raw)
    except (TypeError, ValueError):
        raise FormError(field_name, "must be a number") from None
    if integer and isinstance(value, float):
        if not value.is_integer():
            raise FormError(field_name, "must be a whole number")
        value = int(value)
    if isinstance(value, float) and not math.isfinite(value):
        raise FormError(field_name, "must be a number")
    if low is not None and value < low:
        raise FormError(field_name, f"must be at least {low:g}")
    if high is not None and value > high:
        raise FormError(field_name, f"must be at most {high:g}")
    return value


def _string(
    field_name: str, raw: Any, *, max_length: int, pattern: str | None, password: bool = False
) -> str:
    if not isinstance(raw, str):
        raise FormError(field_name, "must be text")
    value = raw.strip()
    if len(value) > max_length:
        raise FormError(field_name, f"must be at most {max_length} characters")
    # bcrypt reads 72 bytes, not characters. Apps with a longer limit hash in another way.
    if password and max_length <= BCRYPT_BYTES and len(value.encode()) > max_length:
        raise FormError(field_name, f"must be at most {max_length} bytes (accents and emoji take more than one)")
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise FormError(field_name, "must be one line, without control characters")
    if pattern and value and not re.fullmatch(pattern, value):
        raise FormError(field_name, "has an invalid format")
    return value


def clean_values(app: HubApp, raw: dict[str, Any]) -> tuple[dict[str, Any], dict[str, str]]:
    """Check the form: (values, password secrets by environment name). Unknown fields are refused."""
    unknown = sorted(set(raw) - {f.name for f in app.form})
    if unknown:
        raise FormError(unknown[0], "is not a field of this app")
    values: dict[str, Any] = {}
    selects = selected(app, raw)
    secrets: dict[str, str] = {}
    for f in app.form:
        if not visible(f.show_if, selects):
            continue
        given = raw.get(f.name)
        if isinstance(given, str) and f.type in ("string", "password"):
            given = given.strip()
        if given is None or given == "":
            given = f.default
        if given is None or given == "":
            if f.required:
                raise FormError(f.name, "is required")
            continue
        if f.type == "password":
            secrets[f.name.upper()] = _string(
                f.name, given, max_length=f.max_length, pattern=f.pattern, password=True
            )
            continue
        values[f.name] = _clean(f, given)
    return values, secrets


def _form_values(app: HubApp, values: dict[str, Any]) -> dict[str, Any]:
    """Clean values under the form's own names again (table columns go by their "key" when rendered)."""
    out = dict(values)
    for f in app.form:
        if f.type == "table" and f.name in out:
            out[f.name] = [{c.name: row[c.key or c.name] for c in f.columns} for row in out[f.name]]
    return out


def _clean(f: FormField, given: Any) -> Any:
    if f.type == "string":
        return _string(f.name, given, max_length=f.max_length, pattern=f.pattern)
    if f.type in ("integer", "number"):
        return _number(f.name, given, integer=f.type == "integer", low=f.min, high=f.max)
    if f.type == "boolean":
        if not isinstance(given, bool):
            raise FormError(f.name, "must be true or false")
        return given
    if f.type == "select":
        if given not in {option.value for option in f.options}:
            raise FormError(f.name, "is not one of the choices")
        return given
    # table
    if not isinstance(given, list) or len(given) > f.max_rows:
        raise FormError(f.name, f"must be a list of at most {f.max_rows} rows")
    rows = []
    for index, row in enumerate(given):
        if not isinstance(row, dict) or set(row) - {c.name for c in f.columns}:
            raise FormError(f.name, f"row {index + 1} has unknown columns")
        clean_row: dict[str, Any] = {}
        for column in f.columns:
            value = row.get(column.name, column.default)
            where = f"{f.name}[{index + 1}].{column.name}"
            key = column.key or column.name
            if value is None:
                raise FormError(where, "is required")
            if column.type == "string":
                clean_row[key] = _string(where, value, max_length=128, pattern=column.pattern)
                if column.pattern and not clean_row[key]:
                    raise FormError(where, "is required")
            elif column.type in ("integer", "number"):
                integer = column.type == "integer"
                clean_row[key] = _number(where, value, integer=integer, low=column.min, high=column.max)
            elif column.type == "boolean":
                if not isinstance(value, bool):
                    raise FormError(where, "must be true or false")
                clean_row[key] = value
            else:
                if value not in column.options:
                    raise FormError(where, "is not one of the choices")
                clean_row[key] = value
        rows.append(clean_row)
    for column in f.columns:
        if column.unique:
            key = column.key or column.name
            seen = [row[key] for row in rows]
            if len(seen) != len(set(seen)):
                raise FormError(f"{f.name}.{column.name}", "has the same value in two rows")
    return rows


_TOML_BARE_KEY = re.compile(r"[A-Za-z0-9_-]+")


def _toml(value: Any) -> str:
    """A TOML value: a JSON string, number or boolean is a TOML one too; lists and
    tables (form tables) become TOML arrays and inline tables."""
    if isinstance(value, list):
        return "[" + ", ".join(_toml(item) for item in value) + "]"
    if isinstance(value, dict):
        pairs = (
            f"{key if _TOML_BARE_KEY.fullmatch(key) else json.dumps(key, ensure_ascii=False)} = {_toml(item)}"
            for key, item in value.items()
        )
        return "{" + ", ".join(pairs) + "}"
    return json.dumps("" if value is None else value, ensure_ascii=False)


def _encoder(path: str) -> Callable[[Any], str]:
    suffix = Path(path).suffix.lower()
    if suffix == ".toml":
        return _toml
    if suffix in (".json", ".yaml", ".yml"):
        # JSON is YAML.
        return lambda value: json.dumps(value, ensure_ascii=False)

    def plain(value: Any) -> str:
        text = (
            json.dumps(value)
            if isinstance(value, (list, dict))
            else str(value).lower()
            if isinstance(value, bool)
            else str(value)
        )
        if "\n" in text or "\r" in text:
            raise FormError("value", "must be one line")
        return text

    return plain


def _substitute(text: str, values: dict[str, Any], platform: dict[str, str], encode: Callable[[Any], str]) -> str:
    """Fill ${field} with form values (encoded) and ${hub_*} with platform values (as they are).

    Other ${NAME}s (upper case) are left for Compose, which fills them from the Deploy secrets.
    """

    def replace(match: re.Match[str]) -> str:
        name = match.group(1)
        if name.startswith(PLATFORM_PREFIX):
            if name not in platform:
                raise KeyError(f"platform value {name} is not set")
            return platform[name]
        if name.islower():
            return encode(values[name]) if name in values else encode("")
        return match.group(0)

    return _PLACEHOLDER.sub(replace, text)


def _environment(text: str, values: dict[str, Any], platform: dict[str, str]) -> str:
    # "$$" is Compose's plain "$", so the "${name}" of "$${name}" is no placeholder.
    return "$$".join(_substitute(part, values, platform, _env_value) for part in text.split("$$"))


def _env_value(value: Any) -> str:
    # "$" doubled: Compose must not expand a typed "${NAME}" into a secret or host value.
    return (value if isinstance(value, str) else json.dumps(value)).replace("$", "$$")


def pick_variant(
    app: HubApp,
    *,
    family: str | None,
    board: str | None,
    architecture: str | None,
    capabilities: set[str] | None = None,
) -> Variant | None:
    """The first variant whose match fits the device (the last one is the default)."""
    for variant in app.variants:
        match = variant.match
        if match is None:
            return variant
        if match.families and family not in match.families:
            continue
        if match.boards and board not in match.boards:
            continue
        if match.architectures and architecture not in match.architectures:
            continue
        if match.capabilities and not set(match.capabilities) <= (capabilities or set()):
            continue
        return variant
    return None


def render(
    app: HubApp,
    raw_values: dict[str, Any],
    *,
    platform: dict[str, str],
    platform_image: Callable[[str], str],
    registry_host: str = "",
    local_bus_password: str | None = None,
    variant: Variant | None = None,
    application: str | None = None,
    folder: Path | None = None,
) -> RenderedStack:
    """The stack of one app for one variant.

    ``platform`` holds the ``hub_*`` values (broker passwd and ACL, bridge profiles), and
    ``platform_image`` turns a platform image name ("meteor-bridge") into a pullable reference.
    ``application`` is the MeteorCloud application a ``stack.meteorcloud`` app is bound to.
    """
    if app.stack.meteorcloud and not application:
        raise ValueError(f"{app.slug} sends data to MeteorCloud and needs an application")
    folder = folder or app_folder(app.slug)
    values, secrets = clean_values(app, raw_values)
    if app.local_bus is not None:
        if not local_bus_password:
            raise ValueError(f"{app.slug} needs its local broker password")
        secrets[app.local_bus.password_env] = local_bus_password
    files: dict[str, bytes] = {}
    for entry in app.stack.bundle:
        if not visible(entry.show_if, selected(app, values)):
            continue
        data = (folder / entry.source).read_bytes()
        if entry.template:
            data = _substitute(data.decode("utf-8"), values, platform, _encoder(entry.path)).encode("utf-8")
            if entry.path.endswith(".json"):
                json.loads(data)  # a template must still be JSON once filled in
        files[entry.path] = data
    services: list[dict[str, Any]] = []
    secret_env: set[str] = set()
    for service in app.stack.services:
        if not visible(service.show_if, selected(app, values)):
            continue
        item = service.model_dump(
            exclude_none=True, exclude={"platform_image", "secret_env", "optional_env", "host_devices", "show_if"}
        )
        for host_device in service.host_devices:
            path = values.get(host_device.field)
            if path:
                # The app finds the stick at its own name (/dev/zigbee), whatever its path on the device.
                entry = f"{path}:{host_device.target}"
                try:
                    check_devices([entry])
                except ValueError as exc:
                    raise FormError(host_device.field, "is not a device path such as /dev/ttyUSB0") from exc
                item["devices"] = [*item.get("devices", []), entry]
        if service.platform_image:
            item["image"], _, digest = platform_image(service.image).partition("@")
            item.pop("image_digest", None)
            if digest:
                item["image_digest"] = digest
        if variant is not None and variant.image is not None and variant.image.service == service.name:
            item["image"] = f"{service.image.rsplit(':', 1)[0]}:{variant.image.tag}"
            item["image_digest"] = variant.image.digest
        environment = {name: _environment(value, values, platform) for name, value in service.environment.items()}
        if variant is not None:
            overrides = variant.environment.get(service.name, {})
            environment |= {name: _environment(value, values, platform) for name, value in overrides.items()}
        for name in service.optional_env:
            if environment.get(name) == "":
                del environment[name]
        for name in service.secret_env:
            environment[name] = "${" + name + "}"
            secret_env.add(name)
        item["environment"] = environment
        item["files"] = [mount for mount in service.files if mount.split(":", 1)[0].removeprefix("./") in files]
        services.append(item)
    missing = sorted(secret_env - set(secrets))
    for name in missing:
        # An optional password left empty: Compose gets an empty value, not a missing one.
        secrets[name] = ""
    spec: dict[str, Any] = {
        "project_name": app.project_name,
        "services": services,
        "secret_env": sorted(secret_env),
        "files": manifest(files),
        "local_bus": app.stack.local_bus,
    }
    # The device signs in to this installation's registry for these.
    if registry_host:
        own = {f"{s['image']}@{s['image_digest']}" for s in services if s["image"].startswith(f"{registry_host}/")}
        if own:
            spec["registry_images"] = sorted(own)
    if app.stack.meteorcloud:
        spec["meteorcloud"] = {"application": application}
    # Every hub app is watched after an install or update, and goes back to the version before if
    # it does not come up (docs/fleet/rollback.md). An app without its own check gets this one.
    spec["health_check"] = (app.stack.health_check or DEFAULT_HEALTH_CHECK).model_dump()
    # The same checks an uploaded stack gets.
    DockerComposeSpec.model_validate(spec)
    document = compose_document(spec)
    if app.stack.local_bus and LOCAL_BUS_NETWORK in document.get("networks", {}):
        document["networks"][LOCAL_BUS_NETWORK] = {"external": True, "name": LOCAL_BUS_NETWORK}
    return RenderedStack(
        spec=spec,
        compose=to_yaml(document),
        files=files,
        secrets={name: secrets[name] for name in sorted(secret_env)},
        values=values,
        form_values=_form_values(app, values),
        variant=variant.key if variant is not None else None,
    )


def mosquitto_passwd(passwords: dict[str, str], *, salt: Callable[[str], bytes] | None = None) -> str:
    """A Mosquitto password file (PBKDF2-SHA512, ``$7$``, what mosquitto_passwd writes).

    The salt is derived from the user and its password, so the same logins always give the
    same file: rendering the broker again changes nothing on the device. Each password is a
    random per-organization value, so salts never repeat across logins. The salt comes from
    the same PBKDF2 as the hash, so it is no faster a way to guess the password.
    """
    import base64
    import hashlib

    lines = []
    for user in sorted(passwords):
        raw_salt = (
            salt(user)
            if salt
            else hashlib.pbkdf2_hmac("sha512", passwords[user].encode(), f"meteorhub-salt|{user}".encode(), 101, 12)
        )
        digest = hashlib.pbkdf2_hmac("sha512", passwords[user].encode(), raw_salt, 101, 64)
        lines.append(f"{user}:$7$101${base64.b64encode(raw_salt).decode()}${base64.b64encode(digest).decode()}")
    return "\n".join(lines) + "\n"


def mosquitto_acl(users: dict[str, list[str]]) -> str:
    """The broker's ACL: each catalog app's lines under its user."""
    blocks = []
    for user in sorted(users):
        blocks.append("\n".join([f"user {user}", *users[user]]))
    return "\n\n".join(blocks) + "\n"


def platform_values(apps: dict[str, HubApp], passwords: dict[str, str]) -> dict[str, str]:
    """The ``hub_*`` values: the broker's logins and ACL for every catalog app that uses the
    local bus (so installing another app never changes the broker), and the bridge profiles."""
    users = {app.local_bus.user: app.local_bus for app in apps.values() if app.local_bus is not None}
    missing = sorted(set(users) - set(passwords))
    if missing:
        raise ValueError(f"no local broker password for {', '.join(missing)}")
    return {
        "hub_passwd": mosquitto_passwd({user: passwords[user] for user in users}),
        "hub_acl": mosquitto_acl({user: login.acl for user, login in users.items()}),
        "hub_bridge_profiles": ",".join(sorted({app.data.profile for app in apps.values() if app.data})),
    }
