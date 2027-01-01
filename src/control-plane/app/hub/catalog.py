"""MeteorHub catalog: ready-made apps shipped with the control plane.

Each app is a folder in ``catalog/<slug>/`` with ``app.toml`` (the manifest), ``icon.svg``,
``README.md``, ``LICENSE.md`` and ``files/`` (config files, some of them templates). The
catalog is code, not data: it is loaded and checked once at start, so every install of the
stack shows the same apps, and a broken catalog fails CI and start-up, never an install.

``render`` turns an app, the values of its install form and the platform's values into a
``docker_compose`` stack spec, its Compose file and its bundle files (app/hub/render.py).
"""

from __future__ import annotations

import re
import tomllib
from functools import lru_cache
from graphlib import CycleError, TopologicalSorter
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from app.artifacts.app_page import is_plain_svg
from app.artifacts.kinds import HealthCheck, StackService, docker_host_ports

CATALOG_DIR = Path(__file__).parent / "catalog"
SCHEMA = 1

# The shared local network of MeteorHub apps on a device (agent deploy feature local_bus).
LOCAL_BUS_NETWORK = "meteor-local"

_SLUG = r"^[a-z][a-z0-9-]{1,40}$"
_FIELD = r"^[a-z][a-z0-9_]{0,40}$"
_DIGEST = re.compile(r"^sha256:[a-f0-9]{64}$")
_PLACEHOLDER = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
# Values the platform fills in; form fields may not use the prefix.
PLATFORM_PREFIX = "hub_"
# The values render.platform_values gives.
PLATFORM_VALUES = {"hub_passwd", "hub_acl", "hub_bridge_profiles"}
ARCHITECTURES = ("amd64", "arm64", "armv7")


class CatalogError(ValueError):
    """The catalog is broken. Raised at start-up and in CI, never on install."""


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class License(_Strict):
    spdx: str = Field(min_length=2, max_length=64)
    file: str = "LICENSE.md"
    notes: str = ""


class Upstream(_Strict):
    """Where newer versions come from (the weekly update job, scripts/hub)."""

    registry: str
    repository: str
    tag_pattern: str
    track: Literal["patch", "minor", "major"] = "minor"
    notes: str = ""


class Requires(_Strict):
    agent_features: list[str] = Field(default_factory=list)
    # Other hub apps installed with this one (the local broker, the bridge).
    apps: list[str] = Field(default_factory=list)
    memory_mb: int = Field(default=0, ge=0)
    disk_mb: int = Field(default=0, ge=0)


class LocalBus(_Strict):
    """The app's login on the device's local Mosquitto and the topics it may use."""

    user: str = Field(pattern=r"^[a-z][a-z0-9-]{1,30}$")
    # Mosquitto ACL lines without "user": "topic readwrite v1/#".
    acl: list[str] = Field(min_length=1)
    # Environment variable of the app's service that gets the generated password.
    password_env: str = Field(pattern=r"^[A-Z][A-Z0-9_]{1,63}$")

    @field_validator("acl")
    @classmethod
    def _acl_lines(cls, value: list[str]) -> list[str]:
        line = re.compile(r"^(topic|pattern) (read|write|readwrite|deny) [^\s#+]*(#|\+)?[^\s]*$")
        for entry in value:
            if not line.fullmatch(entry):
                raise ValueError(f"ACL line {entry!r} is not 'topic|pattern read|write|readwrite TOPIC'")
        return value


class Data(_Strict):
    """How the app's data reaches MeteorCloud (through the bridge, with this profile)."""

    profile: str = Field(pattern=r"^[a-z][a-z0-9-]{1,40}$")


class Web(_Strict):
    service: str
    port: int = Field(ge=1, le=65535)
    label: str
    login: Literal["app", "none"]
    default_off: bool = False


class FormOption(_Strict):
    value: str
    label: str = ""


class TableColumn(_Strict):
    name: str = Field(pattern=_FIELD)
    # The key written into the rendered file, when the app wants another one ("functionCode").
    key: str | None = Field(default=None, pattern=r"^[A-Za-z][A-Za-z0-9_]{0,40}$")
    label: str = ""
    type: Literal["string", "integer", "number", "boolean", "select"]
    options: list[str] = Field(default_factory=list)
    default: Any = None
    min: float | None = None
    max: float | None = None
    # String columns: a full-match pattern, and whether two rows may share a value.
    pattern: str | None = None
    unique: bool = False

    @model_validator(mode="after")
    def _consistent(self) -> TableColumn:
        if self.pattern is not None:
            if self.type != "string":
                raise ValueError(f"{self.name}: only a string column takes a pattern")
            re.compile(self.pattern)
        return self


class FormField(_Strict):
    name: str = Field(pattern=_FIELD)
    label: str
    help: str = ""
    type: Literal["string", "integer", "number", "boolean", "select", "password", "table"]
    required: bool = False
    default: Any = None
    pattern: str | None = None
    min: float | None = None
    max: float | None = None
    max_length: int = Field(default=256, ge=1, le=4096)
    options: list[FormOption] = Field(default_factory=list)
    columns: list[TableColumn] = Field(default_factory=list)
    max_rows: int = Field(default=100, ge=1, le=1000)
    show_if: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _consistent(self) -> FormField:
        if self.name.startswith(PLATFORM_PREFIX):
            raise ValueError(f"{self.name}: form fields may not start with {PLATFORM_PREFIX}")
        if self.type == "select" and not self.options:
            raise ValueError(f"{self.name}: a select needs options")
        if self.type == "table" and not self.columns:
            raise ValueError(f"{self.name}: a table needs columns")
        if self.type == "password" and self.default is not None:
            raise ValueError(f"{self.name}: a password has no default")
        if self.pattern is not None:
            re.compile(self.pattern)
        return self


class BundleEntry(_Strict):
    """A file of the stack bundle: copied from files/, or rendered when ``template``."""

    path: str = Field(min_length=1, max_length=200)
    source: str = Field(min_length=1, max_length=200)
    template: bool = False
    show_if: dict[str, str] = Field(default_factory=dict)


class HostDevice(_Strict):
    """A host device (a USB stick) whose path the user gives in a form field."""

    field: str
    # Where the app finds it in its container, e.g. /dev/zigbee.
    target: str = Field(pattern=r"^/dev/[A-Za-z0-9._/-]+$")


class HubService(StackService):
    """A stack builder service plus ``platform_image``: an image built with MeteorCloud
    itself (the bridge), whose tag and digest come from the platform, not the catalog."""

    platform_image: bool = False
    secret_env: list[str] = Field(default_factory=list)
    # Left out of the environment when empty, so the image's own default stays.
    optional_env: list[str] = Field(default_factory=list)
    host_devices: list[HostDevice] = Field(default_factory=list, max_length=4)
    # Left out of the stack, with its ports, unless these selects have these values.
    show_if: dict[str, str] = Field(default_factory=dict)


class Stack(_Strict):
    local_bus: bool = False
    # Bind a MeteorCloud application identity (token, METEORCLOUD_*) to every service.
    meteorcloud: bool = False
    health_check: HealthCheck | None = None
    services: list[HubService] = Field(min_length=1, max_length=10)
    bundle: list[BundleEntry] = Field(default_factory=list)


class VariantMatch(_Strict):
    families: list[str] = Field(default_factory=list)
    boards: list[str] = Field(default_factory=list)
    architectures: list[str] = Field(default_factory=list)
    capabilities: list[str] = Field(default_factory=list)


class VariantImage(_Strict):
    service: str
    tag: str
    digest: str


class Variant(_Strict):
    key: str = Field(pattern=r"^[a-z][a-z0-9-]{1,30}$")
    match: VariantMatch | None = None
    image: VariantImage | None = None
    environment: dict[str, dict[str, str]] = Field(default_factory=dict)


class HubApp(_Strict):
    schema_: int = Field(alias="schema")
    slug: str = Field(pattern=_SLUG)
    title: str = Field(min_length=2, max_length=80)
    summary: str = Field(min_length=10, max_length=200)
    categories: list[str] = Field(min_length=1)
    # An install stores it with "+" and a 10 character hash, in 64 characters.
    version: str = Field(pattern=r"^[0-9][0-9A-Za-z.+_-]*-[0-9]+$", max_length=50)
    maturity: Literal["stable", "beta"] = "beta"
    # Shown in the hub but installed only with another app (the broker, the bridge).
    hidden: bool = False
    license: License
    homepage: str = Field(default="", pattern=r"^(https://\S+)?$")
    architectures: list[Literal["amd64", "arm64", "armv7"]] = Field(min_length=1)
    # Keys of built-in device types (app/devices/catalog.py) the app is for; empty: any.
    device_types: list[str] = Field(default_factory=list)
    requires: Requires = Field(default_factory=Requires)
    local_bus: LocalBus | None = None
    data: Data | None = None
    web: Web | None = None
    upstream: Upstream | None = None
    form: list[FormField] = Field(default_factory=list)
    stack: Stack
    variants: list[Variant] = Field(default_factory=list)

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    @property
    def project_name(self) -> str:
        return f"hub-{self.slug}"

    def field(self, name: str) -> FormField | None:
        return next((field for field in self.form if field.name == name), None)

    def agent_features(self) -> list[str]:
        features = set(self.requires.agent_features)
        if any(service.secret_env for service in self.stack.services):
            features.add("compose_secrets")
        if self.stack.local_bus:
            features.add("local_bus")
        return sorted(features)


def _read_app(folder: Path) -> HubApp:
    manifest = folder / "app.toml"
    try:
        raw = tomllib.loads(manifest.read_text(encoding="utf-8"))
        app = HubApp.model_validate(raw)
    except (OSError, tomllib.TOMLDecodeError, ValidationError) as exc:
        raise CatalogError(f"{folder.name}: {exc}") from exc
    return app


def check_app(app: HubApp, folder: Path) -> list[str]:
    """Problems with one app (an empty list when it is fine)."""
    problems: list[str] = []

    def problem(text: str) -> None:
        problems.append(f"{app.slug}: {text}")

    if app.schema_ != SCHEMA:
        problem(f"schema {app.schema_} is not {SCHEMA}")
    if app.slug != folder.name:
        problem(f"slug does not match the folder {folder.name}")
    for name in ("icon.svg", "README.md", app.license.file):
        path = (folder / name).resolve()
        if not path.is_file() or folder.resolve() not in path.parents:
            problem(f"{name} is missing (or not a file of the app)")
    icon = folder / "icon.svg"
    if icon.is_file():
        data = icon.read_bytes()
        if not is_plain_svg(data):
            problem("icon.svg must be an SVG under 50 KB without scripts")
    names = [field.name for field in app.form]
    if len(set(names)) != len(names):
        problem("form field names repeat")
    fields = {field.name: field for field in app.form}

    def check_show_if(where: str, show_if: dict[str, str]) -> None:
        for other, value in show_if.items():
            target = fields.get(other)
            if target is None or target.type != "select" or value not in {o.value for o in target.options}:
                problem(f"{where}: show_if {other}={value} names no select option")

    for field in app.form:
        check_show_if(field.name, field.show_if)
    try:
        TopologicalSorter({field.name: field.show_if for field in app.form}).prepare()
    except CycleError:
        problem("show_if goes in a circle")

    def check_placeholders(where: str, text: str, *, environment: bool = True) -> None:
        if environment:
            text = text.replace("$$", "")  # Compose's own way to write a plain "$"
        for name in _PLACEHOLDER.findall(text):
            if name.startswith(PLATFORM_PREFIX):
                if name not in PLATFORM_VALUES:
                    problem(f"{where}: ${{{name}}} is no platform value")
                continue
            if environment and not name.islower():
                # Compose fills it from the Deploy secrets, and one that is not there is just empty.
                if not any(name in service.secret_env for service in app.stack.services):
                    problem(f"{where}: ${{{name}}} is in no service's secret_env")
                continue
            field = fields.get(name)
            if field is None:
                problem(f"{where}: ${{{name}}} is no form field")
            elif field.type == "password":
                problem(f"{where}: ${{{name}}} is a password; passwords are secrets, given by secret_env")

    services = {service.name: service for service in app.stack.services}
    secret_envs: set[str] = set()
    if all(service.show_if for service in app.stack.services):
        problem("at least one service must always be there")
    for service in app.stack.services:
        check_show_if(service.name, service.show_if)
        for other in service.depends_on:
            if other in services and not services[other].show_if.items() <= service.show_if.items():
                problem(f"{service.name}: depends on {other}, which is not always there with it (show_if)")
        if service.privileged:
            problem(f"{service.name}: privileged containers are not allowed in the hub")
        if service.platform_image:
            if service.image_digest:
                problem(f"{service.name}: a platform image gets its digest from the platform")
        elif not service.image_digest or not _DIGEST.fullmatch(service.image_digest):
            problem(f"{service.name}: image needs a sha256 digest")
        image = service.image.lower()
        if ("redis" in image.split("/")[-1].split(":")[0]) and ":7.2" not in image:
            problem(f"{service.name}: Redis must be 7.2 (or use Valkey)")
        if LOCAL_BUS_NETWORK in service.networks and not app.stack.local_bus:
            problem(f"{service.name}: joins {LOCAL_BUS_NETWORK} but stack.local_bus is off")
        for host_device in service.host_devices:
            field = fields.get(host_device.field)
            if field is None or field.type != "string" or not (field.pattern or "").startswith("^/dev/"):
                problem(
                    f"{service.name}: host device field {host_device.field} needs a string field with a ^/dev/ pattern"
                )
        for name, value in service.environment.items():
            check_placeholders(f"{service.name}: {name}", value)
        for env in service.secret_env:
            secret_envs.add(env)
            if env in service.environment:
                problem(f"{service.name}: {env} is both environment and secret_env")
    if app.local_bus is not None:
        if not app.stack.local_bus:
            problem("local_bus login needs stack.local_bus = true")
        if app.local_bus.password_env not in secret_envs:
            problem(f"local_bus.password_env {app.local_bus.password_env} is no service's secret_env")
    for field in app.form:
        if field.type == "password" and field.name.upper() not in secret_envs:
            problem(f"{field.name}: a password field must be a service's secret_env ({field.name.upper()})")
    if app.web is not None:
        if app.web.service not in services:
            problem(f"web.service {app.web.service} is not a service")
        if app.web.login == "none" and not app.web.default_off:
            problem("a web address without a login must be off by default")
        web_service = services.get(app.web.service)
        # On the device's own network the app opens its port on the device itself.
        on_device = web_service is not None and web_service.network_mode == "host"
        if web_service is not None and not on_device and not any(
            binding.port == app.web.port and binding.protocol == "tcp" and not binding.loopback_only
            for binding in docker_host_ports({"ports": web_service.ports})
        ):
            problem(f"web.port {app.web.port} is not a device port that {app.web.service} publishes")
        if web_service is not None and web_service.show_if:
            problem(f"web.service {app.web.service} must always be there (it has a show_if)")
    if app.data is not None and "meteor-bridge" not in app.requires.apps:
        problem("data needs the meteor-bridge app in requires.apps")
    for entry in app.stack.bundle:
        source = (folder / entry.source).resolve()
        if not source.is_file() or folder.resolve() not in source.parents:
            problem(f"bundle {entry.path}: {entry.source} is not a file of the app")
            continue
        check_show_if(f"bundle {entry.path}", entry.show_if)
        if entry.template:
            check_placeholders(entry.source, source.read_text(encoding="utf-8"), environment=False)
    mounted = {mount.split(":", 1)[0].removeprefix("./") for s in app.stack.services for mount in s.files}
    for path in mounted:
        if path not in {entry.path for entry in app.stack.bundle}:
            problem(f"./{path} is mounted but not in stack.bundle")
    if app.variants:
        if app.variants[-1].match is not None:
            problem("the last variant is the default and has no match")
        for variant in app.variants:
            if variant.image is not None:
                if variant.image.service not in services:
                    problem(f"variant {variant.key}: no service {variant.image.service}")
                if not _DIGEST.fullmatch(variant.image.digest):
                    problem(f"variant {variant.key}: image needs a sha256 digest")
            for service, environment in variant.environment.items():
                if service not in services:
                    problem(f"variant {variant.key}: no service {service}")
                for name, value in environment.items():
                    check_placeholders(f"variant {variant.key}: {name}", value)
    return problems


def check_catalog(apps: dict[str, HubApp], folders: dict[str, Path]) -> list[str]:
    problems: list[str] = []
    users: dict[str, str] = {}
    for slug, app in apps.items():
        problems.extend(check_app(app, folders[slug]))
        for required in app.requires.apps:
            if required not in apps:
                problems.append(f"{slug}: requires unknown app {required}")
        if app.local_bus is not None:
            owner = users.setdefault(app.local_bus.user, slug)
            if owner != slug:
                problems.append(f"{slug}: local bus user {app.local_bus.user} is also {owner}'s")
    return problems


def load(directory: Path = CATALOG_DIR) -> dict[str, HubApp]:
    """Read and check every app; raise CatalogError listing every problem."""
    apps: dict[str, HubApp] = {}
    folders: dict[str, Path] = {}
    for folder in sorted(path for path in directory.iterdir() if path.is_dir() and not path.name.startswith(".")):
        app = _read_app(folder)
        if app.slug in apps:
            raise CatalogError(f"{folder.name}: slug {app.slug} is also {folders[app.slug].name}'s")
        apps[app.slug] = app
        folders[app.slug] = folder
    problems = check_catalog(apps, folders)
    if problems:
        raise CatalogError("MeteorHub catalog: " + "; ".join(problems))
    return apps


@lru_cache(maxsize=1)
def catalog() -> dict[str, HubApp]:
    """The shipped catalog, loaded once."""
    return load(CATALOG_DIR)


def app_folder(slug: str) -> Path:
    return CATALOG_DIR / slug


def local_bus_users(apps: dict[str, HubApp] | None = None) -> dict[str, LocalBus]:
    """Every catalog app's broker login, by user name (the broker knows them all)."""
    apps = catalog() if apps is None else apps
    return {app.local_bus.user: app.local_bus for app in apps.values() if app.local_bus is not None}
