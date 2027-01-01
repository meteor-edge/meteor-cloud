"""An artifact as a MeteorHub app and back (app/hub/from_artifact.py)."""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest

from app.artifacts.app_page import AppPage, AppSetting
from app.artifacts.kinds import ArtifactKind, validate_artifact_spec
from app.artifacts.models import Artifact
from app.hub.archive import write_files
from app.hub.catalog import HubApp, _read_app, app_folder, catalog, check_app
from app.hub.from_artifact import (
    Listing,
    NotReadyError,
    app_files,
    artifact_parts,
    hub_version,
    listing_of,
    special_parts,
)
from app.hub.published import version_key
from app.hub.render import render

DIGEST = "sha256:" + "a" * 64
LISTING = Listing(category="tools", license="MIT", homepage="https://example.com", web_login=True)


def _artifact(kind: ArtifactKind, spec: dict, *, name: str = "Door counter", version: str = "1.4", **more) -> Artifact:
    return Artifact(id=uuid.uuid4(), name=name, version=version, kind=kind, spec=spec, **more)


def _page(**more) -> AppPage:
    return AppPage(summary="Counts people at the door.", readme="# Door counter", **more)


def _app(artifact: Artifact, page: AppPage, into: Path, files: dict[str, bytes] | None = None, **more) -> HubApp:
    """The checked hub app of an artifact, as an install reads it."""
    given = {"slug": "door-counter", "base": None, "architectures": ["arm64"], "device_types": [], **more}
    written = app_files(artifact, page, files or {}, given.pop("listing", LISTING), **given)
    folder = into / given["slug"]
    write_files(written, folder)
    app = _read_app(folder)
    assert check_app(app, folder) == []
    return app


@pytest.mark.parametrize("slug", sorted(catalog()))
def test_a_shipped_app_comes_back_the_same(slug: str, tmp_path: Path) -> None:
    app, folder = catalog()[slug], app_folder(slug)
    parts = artifact_parts(app, folder)
    spec = validate_artifact_spec(ArtifactKind.DOCKER_COMPOSE, parts.spec)
    artifact = _artifact(ArtifactKind.DOCKER_COMPOSE, spec, name=app.title, version=app.version)
    # As it is stored and read again.
    page = AppPage.model_validate(parts.page.stored())
    back = _app(
        artifact,
        page,
        tmp_path,
        parts.files,
        slug=slug,
        base=app,
        listing=listing_of(app, folder),
        architectures=list(app.architectures),
    )

    def plain(value: HubApp) -> dict:
        document = value.model_dump()
        for service in document["stack"]["services"]:
            service["secret_env"] = sorted(service["secret_env"])
        document["stack"]["bundle"] = {
            (entry["path"], entry["template"], str(entry["show_if"])) for entry in document["stack"]["bundle"]
        }
        return document

    assert plain(back) == plain(app)
    for entry in app.stack.bundle:
        assert (tmp_path / slug / "files" / entry.path).read_bytes() == (folder / entry.source).read_bytes()


def test_special_parts_are_named() -> None:
    lines = " ".join(special_parts(catalog()["zigbee2mqtt"]))
    assert "“Zigbee stick” is a device of the host" in lines
    assert "open-mqtt runs only with “MQTT on the local network” set to “Open, without a login”" in lines
    assert "login on the device’s local broker: z2m" in lines


def test_a_single_container(tmp_path: Path) -> None:
    artifact = _artifact(
        ArtifactKind.DOCKER,
        {
            "container_name": "door-counter",
            "ports": ["8080:80"],
            "env": {"CAMERA_URL": "rtsp://camera", "COST": "5$"},
            "volumes": ["data:/data"],
            "command": "serve --port '80'",
            "resources": {"memory_mb": 128},
        },
        image_ref="ghcr.io/acme/door-counter:1.4",
        image_digest=DIGEST,
    )
    page = _page(
        web={"port": 80},
        settings=[
            {"name": "CAMERA_URL", "label": "Camera address", "required": True},
            {"name": "INTERVAL", "label": "Seconds", "type": "number", "default": "5"},
            {"name": "API_KEY", "label": "Key", "type": "password", "required": True},
        ],
    )
    app = _app(artifact, page, tmp_path)
    (service,) = app.stack.services
    assert (app.version, app.title, app.requires.memory_mb) == ("1.4-1", "Door counter", 128)
    assert service.environment == {"CAMERA_URL": "${camera_url}", "INTERVAL": "${interval}", "COST": "5$$"}
    assert (service.secret_env, service.command) == (["API_KEY"], ["serve", "--port", "80"])
    assert (app.web.service, app.web.port, app.web.login) == ("door-counter", 8080, "app")
    assert [(f.name, f.type, f.default) for f in app.form] == [
        ("camera_url", "string", "rtsp://camera"),
        ("interval", "string", "5"),
        ("api_key", "password", None),
    ]


def test_several_containers(tmp_path: Path) -> None:
    services = [
        {
            "name": "web",
            "image": "acme/web:2",
            "image_digest": DIGEST,
            "environment": {
                "URL": "http://${HOST:-db}/$$x",
                "ZONE": "${ZONE}",
                "DB": "postgres://app:${DB_PASSWORD:?needed}@db",
            },
            "ports": ["80:8080"],
            "files": ["./web.conf:/etc/web.conf:ro"],
        },
        {
            "name": "db",
            "image": "postgres:18",
            "image_digest": DIGEST,
            "environment": {"DB_PASSWORD": "${DB_PASSWORD}"},
        },
    ]
    artifact = _artifact(ArtifactKind.DOCKER_COMPOSE, {"services": services, "env": {"ZONE": "UTC"}})
    page = _page(settings=[{"name": "DB_PASSWORD", "label": "Password", "type": "password"}])
    app = _app(artifact, page, tmp_path, {"web.conf": b"x"})
    web, db = app.stack.services
    assert web.environment == {"URL": "http://db/$$x", "ZONE": "UTC", "DB": "postgres://app:${DB_PASSWORD}@db"}
    assert (web.secret_env, db.secret_env, db.environment) == ([], ["DB_PASSWORD"], {})
    assert app.web is None


def test_everything_missing_is_said_at_once() -> None:
    services = [
        {
            "name": "web",
            "image": "acme/web:2",
            "environment": {"API_TOKEN": "abc", "ZONE": "${ZONE}"},
            "ports": ["80:8080"],
        }
    ]
    artifact = _artifact(ArtifactKind.DOCKER_COMPOSE, {"services": services}, version="latest")
    with pytest.raises(NotReadyError) as raised:
        app_files(
            artifact,
            AppPage(web={"port": 81}),
            {},
            Listing(),
            slug="door-counter",
            base=None,
            architectures=["arm64"],
            device_types=[],
        )
    said = str(raised.value)
    parts = ("README", "summary", "category", "license", "latest has none", "API_TOKEN looks", "${ZONE}", "port 81")
    for part in parts:
        assert part in said


def test_other_kinds_are_refused() -> None:
    artifact = _artifact(ArtifactKind.OS_UPDATE, {})
    with pytest.raises(NotReadyError, match="containers only"):
        app_files(
            artifact, _page(), {}, LISTING, slug="os", base=None, architectures=["arm64"], device_types=[]
        )


@pytest.mark.parametrize(
    ("version", "expected"),
    [("1.4", "1.4-1"), ("v2.0.1", "2.0.1-1"), ("2.14.4-5", "2.14.4-5"), ("latest", None), ("1" * 60, None)],
)
def test_hub_versions(version: str, expected: str | None) -> None:
    assert hub_version(version) == expected


def test_versions_are_in_order() -> None:
    ordered = ["1.3-1", "1.4-rc1-1", "1.4-rc2-1", "1.4-1", "1.4-2", "1.4-2-1", "1.4-3", "1.4.1-1", "1.4.1-2", "1.10-1"]
    assert sorted(reversed(ordered), key=version_key) == ordered
    assert version_key("1.4rc1-1") < version_key("1.4-1") < version_key("1.4.1-1")


def _stack(services: list[dict], **spec) -> Artifact:
    given = {"project_name": "x", "services": services, **spec}
    return _artifact(ArtifactKind.DOCKER_COMPOSE, validate_artifact_spec(ArtifactKind.DOCKER_COMPOSE, given))


def test_settings_outside_the_environment(tmp_path: Path) -> None:
    service = {"name": "web", "image": "nginx:1", "image_digest": DIGEST, "command": ["--zone", "${ZONE}"]}
    page = _page(settings=[AppSetting(name="ZONE", label="Zone")])
    with pytest.raises(NotReadyError, match="uses the setting ZONE in its command"):
        _app(_stack([service]), page, tmp_path)
    # A value of the app itself is filled in; "$$" stays a plain "$".
    service["command"] = ["--zone", "${ZONE}", "$$HOME"]
    app = _app(_stack([service], env={"ZONE": "north"}), _page(), tmp_path)
    assert app.stack.services[0].command == ["--zone", "north", "$$HOME"]


def test_an_optional_setting_keeps_the_default(tmp_path: Path) -> None:
    service = {"name": "web", "image": "nginx:1", "image_digest": DIGEST, "environment": {"URL": "http://${HOST:-db}"}}
    app = _app(_stack([service]), _page(settings=[AppSetting(name="HOST", label="Host")]), tmp_path)
    assert next(f.default for f in app.form if f.name == "host") == "db"

    spec = {"container_name": "x", "command": "sh -c 'serve $DATA_DIR'", "env": {"MAX_TOKENS": "4096"}}
    spec = validate_artifact_spec(ArtifactKind.DOCKER, spec)
    single = _artifact(ArtifactKind.DOCKER, spec, image_ref="nginx:1", image_digest=DIGEST)
    app = _app(single, _page(settings=[AppSetting(name="LEVEL", label="Level")]), tmp_path / "single")
    assert app.stack.services[0].command == ["sh", "-c", "serve $$DATA_DIR"]
    folder = tmp_path / "single" / "door-counter"
    quiet = {"platform": {}, "platform_image": lambda name: name}
    assert render(app, {}, folder=folder, **quiet).spec["services"][0]["environment"] == {"MAX_TOKENS": "4096"}
    asked = render(app, {"level": "high"}, folder=folder, **quiet).spec["services"][0]["environment"]
    assert asked["LEVEL"] == "high"


@pytest.mark.parametrize(
    ("name", "value", "secret"),
    [
        ("API_TOKEN", "12345678", True),
        ("CREDENTIAL", "12345678", True),
        ("TOKEN_A", "1", True),
        ("API_KEY", "1234", True),
        ("MAX_TOKENS", "4096", False),
        ("TOKEN_TTL", "30m", False),
        ("ACCESS_TOKEN_EXPIRE_MINUTES", "60", False),
        ("MAX_TOKENS", "ghp_abcdef", True),
        ("USE_TOKEN", "true", False),
        ("API_TOKEN", "false", True),
        ("PASSWORD", "true", True),
    ],
)
def test_only_limits_are_no_secrets(tmp_path: Path, name: str, value: str, secret: bool) -> None:
    artifact = _stack([{"name": "web", "image": "nginx:1", "image_digest": DIGEST, "environment": {name: value}}])
    if not secret:
        assert _app(artifact, _page(), tmp_path).stack.services[0].environment == {name: value}
        return
    with pytest.raises(NotReadyError, match=f"{name} looks like a password"):
        _app(artifact, _page(), tmp_path)


@pytest.mark.parametrize(
    ("first", "second", "problem"),
    [
        ("${HOST:-db}", "${HOST:-cache}", "HOST has different fallbacks"),
        ("${HOST}", "${HOST:-db}", "with the fallback db and without one"),
        ("$HOST", "${HOST:-db}", "with the fallback db and without one"),
        ("${HOST:?needed}", "${HOST:-db}", "with the fallback db and without one"),
        ("${HOST}", "${HOST:+enabled}", "MeteorHub cannot fill in"),
        ("x ${DB_PASSWORD:-changeme}", "", "fallback for the password DB_PASSWORD"),
    ],
)
def test_what_a_setting_cannot_say_is_refused(tmp_path: Path, first: str, second: str, problem: str) -> None:
    settings = [AppSetting(name="HOST", label="Host"), AppSetting(name="DB_PASSWORD", label="P", type="password")]
    services = [
        {"name": name, "image": "nginx:1", "image_digest": DIGEST, "environment": {"URL": value}}
        for name, value in (("web", first), ("worker", second))
    ]
    with pytest.raises(NotReadyError, match=problem):
        _app(_stack(services), _page(settings=settings), tmp_path)


def test_a_setting_compose_insists_on_is_required(tmp_path: Path) -> None:
    environment = {"URL": "http://${HOST:?needed}/", "DB_PASSWORD": "${DB_PASSWORD:?needed}", "ZONE": "${ZONE}"}
    service = {"name": "web", "image": "nginx:1", "image_digest": DIGEST, "environment": environment}
    settings = [
        AppSetting(name="HOST", label="Host"),
        AppSetting(name="DB_PASSWORD", label="Password", type="password"),
        AppSetting(name="ZONE", label="Zone"),
    ]
    app = _app(_stack([service]), _page(settings=settings), tmp_path)
    assert {f.name: f.required for f in app.form} == {"host": True, "db_password": True, "zone": False}


def test_a_default_of_the_page_settles_the_fallbacks(tmp_path: Path) -> None:
    environment = {"A": "${HOST}", "B": "${HOST:-db}", "C": "${HOST:-cache}"}
    service = {"name": "web", "image": "nginx:1", "image_digest": DIGEST, "environment": environment}
    app = _app(_stack([service]), _page(settings=[AppSetting(name="HOST", label="Host", default="here")]), tmp_path)
    assert set(app.stack.services[0].environment.values()) == {"${host}"}
    assert app.form[0].default == "here"


def test_known_values_are_read_as_compose_does(tmp_path: Path) -> None:
    environment = {"A": "${ZONE:+on}", "B": "${NONE:+on}", "C": "${NONE:-north}", "D": "${ZONE:-south}"}
    service = {"name": "web", "image": "nginx:1", "image_digest": DIGEST, "environment": environment}
    app = _app(_stack([service], env={"ZONE": "east", "NONE": ""}), _page(), tmp_path)
    assert app.stack.services[0].environment == {"A": "on", "B": "", "C": "north", "D": "east"}


def test_a_password_in_a_command_is_filled_in_on_the_device(tmp_path: Path) -> None:
    service = {
        "name": "db",
        "image": "valkey/valkey:8",
        "image_digest": DIGEST,
        "environment": {"DB_PASSWORD": "${DB_PASSWORD}"},
        "command": ["valkey-server", "--requirepass", "${DB_PASSWORD}"],
    }
    page = _page(settings=[AppSetting(name="DB_PASSWORD", label="Password", type="password", required=True)])
    readable = {**service, "command": ["valkey-server", "--requirepass", "${DB_PASSWORD:-changeme}"]}
    with pytest.raises(NotReadyError, match="fallback for the password DB_PASSWORD"):
        _app(_stack([readable]), page, tmp_path)
    app = _app(_stack([service]), page, tmp_path)
    quiet = {"platform": {}, "platform_image": lambda name: name}
    rendered = render(app, {"db_password": "s3cret-word"}, folder=tmp_path / "door-counter", **quiet)
    assert "${DB_PASSWORD}" in rendered.compose.split("--requirepass", 1)[1].split("\n")[1]
    assert "s3cret-word" not in rendered.compose and rendered.secrets == {"DB_PASSWORD": "s3cret-word"}


def test_a_new_version_drops_the_health_check_and_changes_the_memory(tmp_path: Path) -> None:
    service = {"name": "web", "image": "nginx:1", "image_digest": DIGEST, "resources": {"memory_mb": 64}}
    check = {"http_url": "http://127.0.0.1:8088/health"}
    first = _app(_stack([service], health_check=check), _page(), tmp_path / "1")
    assert first.stack.health_check is not None and first.requires.memory_mb == 64
    service["resources"] = {"memory_mb": 128}
    second = _app(_stack([service]), _page(), tmp_path / "2", base=first)
    assert second.stack.health_check is None and second.requires.memory_mb == 128
