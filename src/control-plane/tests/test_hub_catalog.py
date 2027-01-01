"""MeteorHub catalog: every shipped app loads, passes its checks and renders (no database)."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import shutil
import tomllib
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from app.artifacts.kinds import DockerComposeSpec
from app.deployments.service import DeploymentService
from app.devices.models import Device
from app.hub.catalog import CATALOG_DIR, CatalogError, FormField, Variant, catalog, load
from app.hub.render import (
    DEFAULT_HEALTH_CHECK,
    FormError,
    clean_values,
    mosquitto_passwd,
    pick_variant,
    platform_values,
    render,
)

APPS = catalog()
PASSWORDS = {app.local_bus.user: f"{app.local_bus.user}-password" for app in APPS.values() if app.local_bus}


def _image(name: str) -> str:
    return f"ghcr.io/meteor-edge/meteorcloud-{name}:1.2.3"


def _render(slug: str, values: dict | None = None):
    app = APPS[slug]
    sample = CATALOG_DIR / slug / "test" / "sample-config.json"
    if values is None:
        values = json.loads(sample.read_text()) if sample.exists() else {}
    return render(
        app,
        values,
        platform=platform_values(APPS, PASSWORDS),
        platform_image=_image,
        local_bus_password=PASSWORDS.get(app.local_bus.user) if app.local_bus else None,
        application="hub-bridge" if app.stack.meteorcloud else None,
    )


def test_initial_apps_are_in_the_catalog() -> None:
    shipped = {"mosquitto", "meteor-bridge", "thingsboard-gateway", "zigbee2mqtt", "zwave-js-ui", "chirpstack"}
    shipped |= {"node-red", "home-assistant", "uptime-kuma", "telegraf", "influxdb", "frigate"}
    assert shipped <= set(APPS)


@pytest.mark.parametrize("slug", sorted(APPS))
def test_every_app_renders_a_valid_stack(slug: str) -> None:
    rendered = _render(slug)
    spec = DockerComposeSpec.model_validate(rendered.spec)
    assert spec.project_name == f"hub-{slug}"
    assert set(rendered.secrets) == set(spec.secret_env)
    # Every image is pinned: by digest, or a platform image with the platform's tag.
    for service in rendered.spec["services"]:
        assert service.get("image_digest") or service["image"].startswith("ghcr.io/meteor-edge/meteorcloud-")
    # No secret value is in the files or the Compose file.
    blob = rendered.compose + "".join(data.decode() for data in rendered.files.values())
    for value in rendered.secrets.values():
        if value:
            assert value not in blob
    if APPS[slug].stack.local_bus:
        assert rendered.spec["local_bus"] is True
        # A service on the device's own network reaches the broker at its loopback port instead.
        on_device = all(service.get("network_mode") == "host" for service in rendered.spec["services"])
        assert ('    external: true\n    name: "meteor-local"' in rendered.compose) is not on_device


def test_every_app_rolls_back_after_a_failed_update(monkeypatch: pytest.MonkeyPatch) -> None:
    """An app with no health_check of its own (an admin-published one) still gets one."""
    for slug in APPS:
        assert _render(slug).spec["health_check"]["rollback"] is True
    bare = APPS["node-red"].model_copy(
        update={"stack": APPS["node-red"].stack.model_copy(update={"health_check": None})}
    )
    monkeypatch.setitem(APPS, "node-red", bare)
    assert _render("node-red").spec["health_check"] == DEFAULT_HEALTH_CHECK.model_dump()


def test_thingsboard_gateway_renders_the_modbus_config() -> None:
    rendered = _render("thingsboard-gateway")
    modbus = json.loads(rendered.files["modbus.json"])
    slave = modbus["master"]["slaves"][0]
    assert slave["host"] == "modbus-sim" and slave["port"] == 5020 and slave["deviceName"] == "Boiler 1"
    assert slave["timeseries"][0] == {
        "tag": "temperature", "address": 0, "type": "16int", "functionCode": 3, "objectsCount": 1, "divider": 10,
    }
    assert rendered.secrets == {"TB_GW_PASSWORD": "tbgw-password"}
    assert "ghcr.io/meteor-edge/meteorcloud-hub-tb-gateway:1.2.3" in rendered.compose


def test_a_value_cannot_break_out_of_its_place_in_a_file() -> None:
    hostile = 'x", "host": "evil'
    with pytest.raises(FormError):  # the host pattern refuses it
        _render("thingsboard-gateway", {"modbus_host": hostile})
    rendered = _render("thingsboard-gateway", {"modbus_host": "plc", "device_name": "Tank A"})
    modbus = json.loads(rendered.files["modbus.json"])
    assert modbus["master"]["slaves"][0]["deviceName"] == "Tank A"
    rows = [{"tag": '"}], "rpc": [{"x', "address": 1}]
    rendered = _render("thingsboard-gateway", {"modbus_host": "plc", "registers": rows})
    assert json.loads(rendered.files["modbus.json"])["master"]["slaves"][0]["timeseries"][0]["tag"] == rows[0]["tag"]


def test_form_values_are_checked() -> None:
    app = APPS["thingsboard-gateway"]
    for values, field in [
        ({}, "modbus_host"),
        ({"modbus_host": "plc", "modbus_port": 70000}, "modbus_port"),
        ({"modbus_host": "plc", "poll_ms": "often"}, "poll_ms"),
        ({"modbus_host": "plc", "registers": [{"tag": "t", "address": 1, "type": "float128"}]}, "registers[1].type"),
        ({"modbus_host": "plc", "registers": [{"tag": "t", "address": 1, "colour": "red"}]}, "registers"),
        ({"modbus_host": "plc", "nope": 1}, "nope"),
        ({"modbus_host": "plc\nx"}, "modbus_host"),
    ]:
        with pytest.raises(FormError) as caught:
            clean_values(app, values)
        assert caught.value.field == field, values
    values, secrets = clean_values(app, {"modbus_host": "plc"})
    assert values["modbus_port"] == 502 and values["poll_ms"] == 5000 and secrets == {}


def test_broker_gets_every_apps_login_and_acl() -> None:
    rendered = _render("mosquitto")
    acl = rendered.files["acl"].decode()
    assert "user tbgw\ntopic readwrite v1/#" in acl
    assert "user bridge\ntopic read #" in acl
    passwd = rendered.files["passwd"].decode().splitlines()
    assert sorted(line.split(":")[0] for line in passwd) == sorted(PASSWORDS)
    for line in passwd:
        assert "-password" not in line


def test_mosquitto_password_hash_format() -> None:
    line = mosquitto_passwd({"bridge": "secret"}, salt=lambda _user: b"0123456789ab").strip()
    user, rest = line.split(":", 1)
    _, scheme, iterations, salt, digest = rest.split("$")
    assert (user, scheme, iterations) == ("bridge", "7", "101")
    assert base64.b64decode(salt) == b"0123456789ab"
    assert base64.b64decode(digest) == hashlib.pbkdf2_hmac("sha512", b"secret", b"0123456789ab", 101, 64)


def test_bridge_is_bound_and_reads_every_profile() -> None:
    rendered = _render("meteor-bridge")
    assert rendered.spec["meteorcloud"] == {"application": "hub-bridge"}
    profiles = sorted({app.data.profile for app in APPS.values() if app.data})
    assert "telegraf" in profiles
    assert f'BRIDGE_PROFILES: "{",".join(profiles)}"' in rendered.compose
    with pytest.raises(ValueError):
        render(APPS["meteor-bridge"], {}, platform=platform_values(APPS, PASSWORDS), platform_image=_image,
               local_bus_password="x")


def test_a_hidden_select_counts_as_its_default() -> None:
    def pick(name: str, *values: str, **show_if: str) -> FormField:
        options = [{"value": value} for value in values]
        return FormField(
            name=name, label=name, type="select", default=values[0], options=options, show_if=show_if
        )

    app = APPS["node-red"].model_copy(
        update={
            "form": [
                FormField(name="host", label="Host", type="string", show_if={"transport": "tcp"}),
                pick("transport", "serial", "tcp", mode="on"),
                pick("mode", "off", "on"),
            ]
        }
    )
    given = {"mode": "off", "transport": "tcp", "host": "plc"}
    values, _ = clean_values(app, given)
    # What is kept gives the same again.
    assert values == {"mode": "off"} == clean_values(app, values)[0]
    assert clean_values(app, {**given, "mode": "on"})[0] == {**given, "mode": "on"}


def test_variants_pick_the_first_match_and_fall_back_to_the_default() -> None:
    app = APPS["thingsboard-gateway"].model_copy(deep=True)
    app.variants = [
        Variant(key="jetson", match={"families": ["jetson"]}, environment={"gateway": {"X": "1"}}),
        Variant(key="standard"),
    ]
    assert pick_variant(app, family="jetson", board=None, architecture="arm64").key == "jetson"
    assert pick_variant(app, family="raspberry-pi", board=None, architecture="arm64").key == "standard"


def test_old_agents_are_skipped_for_hub_apps() -> None:
    spec = _render("mosquitto").spec
    old = Device(name="old", metadata_={"capabilities": {"deploy_kinds": ["docker_compose"], "deploy_features": []}})
    assert "too old" in DeploymentService.missing_feature(old, spec)
    unknown = Device(name="unknown", metadata_={})
    assert "MeteorHub" in DeploymentService.missing_feature(unknown, spec)
    new = Device(name="new", metadata_={"capabilities": {"deploy_kinds": ["docker_compose"],
                                                         "deploy_features": ["local_bus"]}})
    assert DeploymentService.missing_feature(new, spec) is None


def _broken_copy(tmp_path: Path, slug: str, edit) -> Path:
    root = tmp_path / "catalog"
    shutil.copytree(CATALOG_DIR, root)
    manifest = root / slug / "app.toml"
    manifest.write_text(edit(manifest.read_text()))
    return root


@pytest.mark.parametrize(
    ("slug", "edit", "problem"),
    [
        ("mosquitto", lambda t: t.replace('image_digest = "sha256:fa1', 'image_digest = "sha256:xa1'), "image_digest"),
        (
            "mosquitto",
            lambda t: t.replace('networks = ["meteor-local",', 'privileged = true\nnetworks = ["meteor-local",'),
            "privileged",
        ),
        ("mosquitto", lambda t: t.replace('slug = "mosquitto"', 'slug = "broker"'), "folder"),
        ("thingsboard-gateway", lambda t: t.replace('secret_env = ["TB_GW_PASSWORD"]', "secret_env = []"),
         "password_env"),
        ("thingsboard-gateway", lambda t: t.replace('acl = ["topic readwrite v1/#"]', 'acl = ["topic readwrite"]'),
         "ACL"),
        ("thingsboard-gateway", lambda t: t.replace('requires = { apps = ["mosquitto", "meteor-bridge"]',
                                                    'requires = { apps = ["mosquitto"]'), "meteor-bridge"),
        (
            "thingsboard-gateway",
            lambda t: t.replace(
                'image = "hub-tb-gateway"\nplatform_image = true',
                'image = "redis:7-alpine"\nimage_digest = "sha256:' + "a" * 64 + '"',
            ),
            "Redis",
        ),
        ("thingsboard-gateway", lambda t: t.replace('TB_GW_HOST = "mosquitto"', 'TB_GW_HOST = "${typo}"'), "${typo}"),
        ("meteor-bridge", lambda t: t.replace("hub_bridge_profiles", "hub_bridge_profile"), "no platform value"),
        ("meteor-bridge", lambda t: t.replace("hub_bridge_profiles", "hub_BRIDGE_profiles"), "no platform value"),
        (
            "zigbee2mqtt",
            lambda t: t + "".join(
                f'\n[[form]]\nname = "{a}"\nlabel = "{a}"\ntype = "select"\n'
                f'options = [{{ value = "on" }}]\nshow_if = {{ {b} = "on" }}\n'
                for a, b in (("first", "second"), ("second", "first"))
            ),
            "in a circle",
        ),
        ("thingsboard-gateway", lambda t: t.replace('TB_GW_HOST = "mosquitto"', 'TB_GW_HOST = "${NO}"'), "secret_env"),
        # A stick path must come from a form field that only takes /dev paths.
        ("zigbee2mqtt", lambda t: t.replace('field = "serial_port"', 'field = "adapter"'), "host device field"),
        (
            "zigbee2mqtt",
            lambda t: t.replace("pattern = '^/dev/", "pattern = '^/"),
            "host device field",
        ),
        (
            "zigbee2mqtt",
            lambda t: t.replace('name = "open-mqtt"\nshow_if = { open_mqtt = "on" }',
                                'name = "open-mqtt"\nshow_if = { open_mqtt = "yes" }'),
            "open-mqtt: show_if open_mqtt=yes names no select option",
        ),
        (
            "zigbee2mqtt",
            lambda t: t.replace("[stack.services.environment]",
                                '[stack.services.depends_on]\nopen-mqtt = "service_started"\n'
                                "\n[stack.services.environment]"),
            "zigbee2mqtt: depends on open-mqtt, which is not always there",
        ),
        (
            "zigbee2mqtt",
            lambda t: t.replace('service = "zigbee2mqtt", port = 8080', 'service = "open-mqtt", port = 1883'),
            "web.service open-mqtt must always be there",
        ),
    ],
)
def test_catalog_check_refuses_broken_apps(tmp_path: Path, slug: str, edit, problem: str) -> None:
    with pytest.raises(CatalogError) as caught:
        load(_broken_copy(tmp_path, slug, edit))
    assert problem in str(caught.value)


def test_two_folders_may_not_have_the_same_slug(tmp_path: Path) -> None:
    root = _broken_copy(tmp_path, "mosquitto", lambda t: t)
    shutil.copytree(root / "mosquitto", root / "a-mosquitto")
    with pytest.raises(CatalogError, match="slug mosquitto is also a-mosquitto's"):
        load(root)


def test_a_blank_value_is_not_filled_in() -> None:
    with pytest.raises(FormError, match="modbus_host: is required"):
        _render("thingsboard-gateway", {"modbus_host": "   "})
    for slug in ("zigbee2mqtt", "zwave-js-ui"):
        with pytest.raises(FormError, match="web_password: is required"):
            _render(slug, {"web_password": "   "})


def test_a_variants_environment_is_filled_in() -> None:
    app = APPS["thingsboard-gateway"]
    variant = Variant(key="standard", environment={"gateway": {"MACHINE": "${device_name} $${device_name}"}})
    stack = render(
        app,
        {"modbus_host": "plc", "device_name": "Tank A"},
        platform=platform_values(APPS, PASSWORDS),
        platform_image=_image,
        local_bus_password="secret",
        variant=variant,
    )
    assert stack.spec["services"][0]["environment"]["MACHINE"] == "Tank A $${device_name}"  # "$$": Compose's "$"


def test_template_may_not_use_a_password(tmp_path: Path) -> None:
    root = _broken_copy(
        tmp_path,
        "thingsboard-gateway",
        lambda t: t.replace('secret_env = ["TB_GW_PASSWORD"]', 'secret_env = ["TB_GW_PASSWORD", "PLC_PASSWORD"]')
        + '\n[[form]]\nname = "plc_password"\nlabel = "PLC password"\ntype = "password"\n',
    )
    template = root / "thingsboard-gateway" / "files" / "modbus.json"
    template.write_text(template.read_text().replace('"type": "tcp"', '"type": "tcp", "pw": ${plc_password}'))
    with pytest.raises(CatalogError) as caught:
        load(root)
    assert "${plc_password} is a password" in str(caught.value)


def test_broker_files_are_the_same_on_every_render() -> None:
    first, second = _render("mosquitto"), _render("mosquitto")
    assert first.files == second.files and first.spec == second.spec


def test_a_typed_dollar_is_not_expanded_by_compose() -> None:
    from app.hub.render import _env_value

    assert _env_value("${BRIDGE_MQTT_PASSWORD}") == "$${BRIDGE_MQTT_PASSWORD}"


def test_local_bus_is_content_and_left_out_when_off() -> None:
    from app.artifacts.kinds import ArtifactKind, validate_artifact_spec
    from app.deployments.install import CONTENT_FIELDS

    assert "local_bus" in CONTENT_FIELDS  # a Deploy cannot turn it on or off
    assert "local_bus" not in validate_artifact_spec(ArtifactKind.DOCKER_COMPOSE, {"project_name": "x"})
    assert validate_artifact_spec(ArtifactKind.DOCKER_COMPOSE, {"project_name": "x", "local_bus": True})["local_bus"]


@pytest.mark.parametrize(("slug", "target"), [("zigbee2mqtt", "/dev/zigbee"), ("zwave-js-ui", "/dev/zwave")])
def test_stick_path_from_the_form_becomes_a_device(slug: str, target: str) -> None:
    rendered = _render(slug, {"serial_port": "/dev/ttyACM1", "web_password": "secret-1"})
    (service,) = rendered.spec["services"]
    assert service["devices"] == [f"/dev/ttyACM1:{target}"]
    assert "host_devices" not in service
    # Passwords go to Deploy secrets only: the compose file names them, never holds them.
    assert rendered.secrets["WEB_PASSWORD"] == "secret-1" and "secret-1" not in rendered.compose


@pytest.mark.parametrize("path", ["/etc/passwd", "/dev/../etc/shadow", "/dev/tty:/dev/mem", "/dev/a b", "dev/ttyUSB0"])
def test_stick_path_must_be_a_device(path: str) -> None:
    with pytest.raises(FormError) as caught:
        _render("zigbee2mqtt", {"serial_port": path, "web_password": "secret-1"})
    assert caught.value.field == "serial_port"


def test_zigbee2mqtt_opens_mqtt_only_when_asked() -> None:
    values = {"serial_port": "/dev/ttyACM0", "web_password": "secret-1"}
    # Also what an update of an install from before the choice gets.
    closed = _render("zigbee2mqtt", values)
    assert [service["name"] for service in closed.spec["services"]] == ["zigbee2mqtt"] and not closed.files
    opened = _render("zigbee2mqtt", values | {"open_mqtt": "on"})
    assert opened.spec["services"][1]["ports"] == ["1883:1883", "9001:9001"]
    # The update job looks at each app's own image: move this pin together with the broker's.
    [broker] = _render("mosquitto").spec["services"]
    for key in ("image", "image_digest"):
        assert opened.spec["services"][1][key] == broker[key]
    assert "show_if" not in opened.spec["services"][1]
    rules = opened.files["open-mqtt.acl"].decode().splitlines()
    # Without a login nobody pairs devices, saves extensions (code), or reads backups with the network key.
    assert not [rule for rule in rules if rule.startswith("topic write") and "bridge" in rule]
    assert not [rule for rule in rules if "write" in rule and rule.endswith("/#")]
    assert "topic deny zigbee2mqtt/bridge/response/#" in rules
    assert "allow_anonymous false" in _render("mosquitto").files["mosquitto.conf"].decode()


def test_web_password_is_required_for_stick_apps() -> None:
    for slug in ("zigbee2mqtt", "zwave-js-ui"):
        with pytest.raises(FormError) as caught:
            _render(slug, {"serial_port": "/dev/ttyACM0"})
        assert caught.value.field == "web_password"


def test_chirpstack_gets_only_its_regions_file_and_topics() -> None:
    rendered = _render("chirpstack", {"region": "us915_1", "web_password": "lora-pass-1"})
    assert sorted(rendered.files) == ["chirpstack.toml", "init-extensions.sql", "region_us915_1.toml", "start.sh"]
    assert 'enabled_regions=["us915_1"]' in rendered.files["chirpstack.toml"].decode()
    services = {service["name"]: service for service in rendered.spec["services"]}
    assert services["chirpstack"]["files"][-1] == "./region_us915_1.toml:/etc/chirpstack/region_us915_1.toml:ro"
    bridge_env = services["gateway-bridge"]["environment"]
    assert bridge_env["INTEGRATION__MQTT__EVENT_TOPIC_TEMPLATE"].startswith("us915_1/gateway/")
    # Passwords are Compose values from the Deploy secrets, never in the files.
    for content in rendered.files.values():
        assert b"lora-pass-1" not in content and b"chirpstack-password" not in content
    assert services["postgres"]["environment"]["POSTGRES_PASSWORD"] == "${CHIRPSTACK_MQTT_PASSWORD}"
    assert services["chirpstack"]["entrypoint"] == ["sh"]
    # ChirpStack refuses shorter ones only after the install has begun.
    with pytest.raises(FormError):
        _render("chirpstack", {"web_password": "lora-12"})


def test_node_red_gets_its_login_from_the_environment_only() -> None:
    rendered = _render("node-red")
    (service,) = rendered.spec["services"]
    assert service["command"] == ["--settings", "/meteor/settings.js"]
    assert rendered.secrets["WEB_PASSWORD"] == "flows-pass-123"
    assert b"flows-pass-123" not in rendered.files["settings.js"]
    assert "process.env.WEB_PASSWORD" in rendered.files["settings.js"].decode()


def test_home_assistant_makes_its_owner_before_it_starts() -> None:
    rendered = _render("home-assistant")
    (service,) = rendered.spec["services"]
    assert service["entrypoint"] == ["sh"] and service["command"] == ["/meteor/start.sh"]
    assert service["network_mode"] == "host"  # finds devices in the home by broadcast
    start = rendered.files["start.sh"].decode()
    assert start.index("meteor_owner.py") < start.index("exec /init")
    assert rendered.secrets == {"WEB_PASSWORD": "home-pass-123", "LOCAL_MQTT_PASSWORD": "hass-password"}
    assert all(b"home-pass-123" not in content for content in rendered.files.values())


def test_uptime_kuma_sets_its_login_before_the_page_opens() -> None:
    rendered = _render("uptime-kuma")
    (service,) = rendered.spec["services"]
    assert service["command"] == ["/meteor/start.sh"]
    start = rendered.files["start.sh"].decode()
    # The first run binds to the container only; the login is set before the real start.
    assert start.index("UPTIME_KUMA_HOST=127.0.0.1") < start.index("meteor_owner.js set") < start.index("exec node")
    assert "meteorhub-ready" in service["healthcheck"]["test"][1]
    assert rendered.secrets == {"WEB_PASSWORD": "kuma-pass-123"}
    assert all(b"kuma-pass-123" not in content for content in rendered.files.values())


def test_a_password_is_limited_in_bytes_for_bcrypt() -> None:
    app = catalog()["uptime-kuma"]
    clean_values(app, {"web_password": "ü" * 36})  # 72 bytes
    with pytest.raises(FormError, match="bytes"):
        clean_values(app, {"web_password": "ü" * 37})
    # Apps with a longer limit do not use bcrypt: a password they accepted keeps working.
    clean_values(APPS["zwave-js-ui"], {"serial_port": "/dev/ttyACM0", "web_password": "ü" * 128})


def test_toml_templates_get_toml_tables() -> None:
    rendered = _render("telegraf")
    opcua = tomllib.loads(rendered.files["opcua.toml"].decode())["inputs"]["opcua"][0]
    assert opcua["endpoint"] == "opc.tcp://opcplc:50000"
    assert opcua["nodes"][0] == {"name": "step_up", "namespace": "3", "identifier_type": "s", "identifier": "StepUp"}
    assert opcua["tags"] == {"meteor_protocol": "opcua", "meteor_thing": "Press 7"}
    # A name with quotes stays one TOML string.
    values = json.loads((CATALOG_DIR / "telegraf" / "test" / "sample-config.json").read_text())
    values["opcua_nodes"] = [{"name": "a_b", "namespace": "2", "identifier_type": "s", "identifier": 'x\\y "z" = 1'}]
    nodes = tomllib.loads(_render("telegraf", values).files["opcua.toml"].decode())["inputs"]["opcua"][0]["nodes"]
    assert nodes == values["opcua_nodes"]


def test_telegraf_files_follow_the_form() -> None:
    values = {"opcua": "off", "system": "on", "history": "off"}
    rendered = _render("telegraf", values)
    assert sorted(rendered.files) == ["system.toml", "telegraf.toml"]
    (service,) = rendered.spec["services"]
    assert all("opcua" not in mount and "influxdb" not in mount for mount in service["files"])
    assert "$LOCAL_MQTT_PASSWORD" in rendered.files["telegraf.toml"].decode()


def test_influxdb_takes_its_token_from_the_form() -> None:
    rendered = _render("influxdb")
    assert rendered.secrets == {"INFLUXDB_TOKEN": "apiv3_sample-token-0123456789abcdef"}
    assert "--admin-token-file" in rendered.files["start.sh"].decode()
    with pytest.raises(FormError):
        _render("influxdb", {"influxdb_token": "too-short"})


@pytest.mark.parametrize(
    "row",
    [
        {"name": "", "identifier": "a"},
        {"name": "ok", "identifier": ""},
        {"name": "ok", "namespace": "abc", "identifier": "a"},
        {"name": "ok", "identifier": "$LOCAL_MQTT_PASSWORD"},
        {"name": "ok", "identifier": "a\x7fb"},  # not allowed in TOML
        {"name": "Quality", "identifier": "a"},  # Telegraf's own field
    ],
)
def test_telegraf_refuses_nodes_it_cannot_read(row: dict) -> None:
    values = {"opcua_endpoint": "opc.tcp://plc:4840", "opcua_nodes": [row]}
    with pytest.raises(FormError):
        clean_values(APPS["telegraf"], values)


def test_a_unique_column_refuses_the_same_value_twice() -> None:
    row = {"name": "temp", "namespace": "2", "identifier_type": "s", "identifier": "a"}
    values = {"opcua_endpoint": "opc.tcp://plc:4840", "opcua_nodes": [row, row | {"identifier": "b"}]}
    with pytest.raises(FormError, match="two rows"):
        clean_values(APPS["telegraf"], values)


def test_telegraf_always_has_an_input() -> None:
    rendered = _render("telegraf", {"opcua": "off", "system": "off", "history": "off"})
    config = tomllib.loads(rendered.files["telegraf.toml"].decode())
    assert "internal" in config["inputs"] and config["outputs"]["mqtt"][0]["namedrop"] == ["internal*"]


def test_frigate_keeps_its_camera_secret_and_its_open_port_inside() -> None:
    rendered = _render("frigate")
    (service,) = rendered.spec["services"]
    assert service["ports"] == ["8971:8971"]  # never 5000, Frigate's port without a login
    assert service["shm_size_mb"] == 256
    assert rendered.secrets == {"WEB_PASSWORD": "frigate-pass-123", "FRIGATE_CAMERA_URL": "rtsp://127.0.0.1:8554/none"}
    config = yaml.safe_load(rendered.files["config.yml"])
    camera = config["cameras"]["front_door"]
    assert camera["ffmpeg"]["inputs"][0]["path"] == "{FRIGATE_CAMERA_URL}"
    assert config["record"]["enabled"] is True and config["tls"]["enabled"] is False
    assert all(b"rtsp://127.0.0.1" not in content for content in rendered.files.values())
    assert 'shm_size: "256m"' in rendered.compose


def _home_assistant_owner_script():
    """files/meteor_owner.py without Home Assistant installed: its imports are stubbed."""
    import importlib.util
    import sys
    import types

    names = [
        "bcrypt",
        "homeassistant",
        "homeassistant.auth",
        "homeassistant.auth.const",
        "homeassistant.auth.providers",
        "homeassistant.auth.providers.homeassistant",
        "homeassistant.components",
        "homeassistant.components.http",
        "homeassistant.config_entries",
        "homeassistant.core",
        "homeassistant.helpers",
        "homeassistant.helpers.device_registry",
        "homeassistant.helpers.storage",
        "homeassistant.util",
    ]
    stubs = {}
    for name in names:
        module = types.ModuleType(name)
        module.__getattr__ = lambda attribute: object  # type: ignore[method-assign]
        stubs[name] = module
    path = CATALOG_DIR / "home-assistant" / "files" / "meteor_owner.py"
    spec = importlib.util.spec_from_file_location("meteor_owner_test", path)
    module = importlib.util.module_from_spec(spec)
    saved = {name: sys.modules.get(name) for name in names}
    sys.modules.update(stubs)
    try:
        spec.loader.exec_module(module)
    finally:
        for name, old in saved.items():
            if old is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = old
    return module


def test_home_assistants_files_are_replaced_whole(tmp_path: Path) -> None:
    script = _home_assistant_owner_script()
    real, link = tmp_path / "real.yaml", tmp_path / "configuration.yaml"
    real.write_text("old")
    link.symlink_to(real)
    script.replace_file(link, b"new", 0o600)
    assert link.is_symlink() and real.read_text() == "new" and real.stat().st_mode & 0o777 == 0o600
    assert sorted(path.name for path in tmp_path.iterdir()) == ["configuration.yaml", "real.yaml"]


def test_home_assistant_trusts_the_web_address_proxy() -> None:
    script = _home_assistant_owner_script()
    trusted = ["10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10", "127.0.0.1/32", "::1/128"]
    # Home Assistant's default web settings, as kept in .storage/http.
    default = {"server_port": 8123, "ip_ban_enabled": True, "created_at": "2026-12-24T17:00:00+00:00"}

    settings, done = script.with_proxy_trust(default)
    assert settings == {**default, "use_x_forwarded_for": True, "trusted_proxies": trusted}
    assert done == "added use_x_forwarded_for and trusted_proxies to the web settings"
    assert "use_x_forwarded_for" not in default  # the store's own dict is not changed in place
    # Running again changes nothing.
    assert script.with_proxy_trust(settings)[0] == settings

    # Only the missing one is added; the owner's own list, or their choice to turn it off, is kept.
    own, done = script.with_proxy_trust({**default, "trusted_proxies": ["10.8.0.1/32"]})
    assert own["trusted_proxies"] == ["10.8.0.1/32"] and own["use_x_forwarded_for"] is True
    assert done == "added use_x_forwarded_for to the web settings"
    off = {**default, "use_x_forwarded_for": False, "trusted_proxies": []}
    settings, done = script.with_proxy_trust(off)
    assert settings == off and "left as they are" in done

    # The block earlier versions put in configuration.yaml is taken out; anything else stays.
    yaml_text = "default_config:\n" + script.OLD_HTTP_BLOCK + "\nlogger:\n  default: info\n"
    cleaned = script.without_old_block(yaml_text)
    assert "http:" not in cleaned
    assert yaml.safe_load(cleaned) == {"default_config": None, "logger": {"default": "info"}}
    # Lines the owner added under it: the file is left alone rather than broken.
    extended = "default_config:\n" + script.OLD_HTTP_BLOCK + "    - 10.8.0.1\n"
    assert script.without_old_block(extended) == extended
    # A comment between them does not end the block, a new section after it does.
    commented = "scene: !include scenes.yaml\n" + script.OLD_HTTP_BLOCK + "# mine\n\n  ip_ban_enabled: true\n"
    assert script.without_old_block(commented) == commented
    indented = "a:\n  b: >\n    text\n" + script.OLD_HTTP_BLOCK + "    # - 10.8.0.1\nlogger:\n"
    assert script.without_old_block(indented) == indented
    section = script.without_old_block(script.OLD_HTTP_BLOCK + "# mine\nlogger:\n  default: info\n")
    assert "# mine" in section and yaml.safe_load(section) == {"logger": {"default": "info"}}
    own_yaml = "http:\n  server_port: 8123\n"
    assert script.without_old_block(own_yaml) == own_yaml


def test_home_assistant_gets_the_local_broker_once_and_keeps_the_owners_choice() -> None:
    script = _home_assistant_owner_script()
    now = "2026-12-24T17:00:00+00:00"
    entries, done = script.with_local_broker([], "one", False, now)
    assert done.startswith("added")
    assert entries[0]["domain"] == "mqtt"
    assert entries[0]["data"] == {"broker": "127.0.0.1", "port": 11883, "username": "hass", "password": "one"}
    # The port and login are the ones the broker and the app have.
    apps = catalog()
    assert "127.0.0.1:11883:1883" in apps["mosquitto"].stack.services[0].ports
    assert apps["home-assistant"].local_bus.user == "hass"

    # A new password reaches it; what the owner set on it stays.
    entries[0]["options"] = {"birth_message": {}}
    again, _ = script.with_local_broker(entries, "two", True, now)
    assert again[0]["data"]["password"] == "two" and again[0]["options"] == {"birth_message": {}}

    own = [{"entry_id": "abc", "domain": "mqtt", "data": {"broker": "10.0.0.9"}}]
    assert script.with_local_broker(own, "one", False, now)[0] == own  # an MQTT of the owner's
    assert script.with_local_broker([], "one", True, now)[0] == []  # the owner removed ours
    moved = [{**entries[0], "data": {**entries[0]["data"], "broker": "10.0.0.9"}}]
    assert script.with_local_broker(moved, "two", True, now)[0] == moved


def test_home_assistant_does_not_bring_back_a_removed_broker_after_a_cut_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first start saved the entry and was stopped before it left its marker."""
    script = _home_assistant_owner_script()
    saved = {"entries": script.with_local_broker([], "one", False, "2026-12-24T17:00:00+00:00")[0]}

    class FakeStore:
        def __init__(self, hass: object) -> None: ...

        async def async_load(self) -> dict:
            return dict(saved)

        async def async_save(self, data: dict) -> None:
            saved.update(data)

    monkeypatch.setattr(script, "ConfigEntryStore", FakeStore)
    monkeypatch.setattr(script, "dt_util", SimpleNamespace(utcnow=lambda: datetime.now(UTC)))
    monkeypatch.setattr(script, "MQTT_MARKER", tmp_path / "meteorhub_mqtt")
    asyncio.run(script.use_local_broker(object(), "one"))
    assert len(saved["entries"]) == 1
    saved["entries"] = []  # removed on Home Assistant's page
    asyncio.run(script.use_local_broker(object(), "one"))
    assert saved["entries"] == []
