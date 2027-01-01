"""MeteorHub end to end on Docker: install through the API, run what the device gets, see the data.

Runs only with HUB_E2E=1 (``make hub-e2e``): it needs Docker and the images
``$HUB_E2E_IMAGE_PREFIX{meteor-bridge,hub-tb-gateway}:$HUB_E2E_IMAGE_TAG``. See tests/hub-e2e/README.md.
"""

from __future__ import annotations

import io
import json
import os
import subprocess
import time
import urllib.error
import urllib.request
import uuid
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.artifacts.models import Artifact
from app.core.config import get_settings
from app.core.secretbox import unseal
from app.deployments.models import Deployment
from app.deployments.secrets import DeploymentSecrets
from app.devices.models import Device, DeviceType
from app.hub.catalog import CATALOG_DIR, catalog
from app.hub.models import HubLocalLogin
from app.hub.service import HubService
from tests.conftest import auth_header, create_org_with_owner, create_user
from tests.storage import InMemoryObjectStorage

pytestmark = pytest.mark.skipif(os.environ.get("HUB_E2E") != "1", reason="needs Docker: make hub-e2e")

ASSETS = Path(__file__).resolve().parents[3] / "tests" / "hub-e2e"
PYTHON = "python:3.13-alpine@sha256:2dafa4c95926379dcc636436837cce19e084c7c42cf65f141e011529febca06e"
# The OPC UA PLC simulator (MIT, test only).
OPC_PLC = "mcr.microsoft.com/iotedge/opc-plc@sha256:a06cd75498679c8b9d7e3ecfdabe9f62c7f142c848027adbdd5123439b45d495"
NETWORK = "meteor-local"
APP_TOKEN = "mca_e2e"
TOKEN_PATH = "/run/secrets/meteorcloud-token"  # the agent's runtime.TokenMountPath
CAPS = {
    "docker": True,
    "docker_compose": True,
    "deploy_kinds": ["docker", "docker_compose"],
    "deploy_features": ["compose_secrets", "local_bus", "run_options"],
}


def docker(*args: str, check: bool = True, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(["docker", *args], cwd=cwd, capture_output=True, text=True, timeout=600)
    if check and result.returncode != 0:
        raise AssertionError(f"docker {' '.join(args)} failed:\n{result.stdout}\n{result.stderr}")
    return result


def dotenv(values: dict[str, str]) -> str:
    """Like the agent's .env (single quotes are literal for Compose)."""
    assert all("'" not in value for value in values.values())
    return "".join(f"{name}='{value}'\n" for name, value in sorted(values.items()))


def _refuse_real_apps() -> None:
    """The network and project names are the device's own, so stop before touching a real MeteorHub here."""
    label = '{{.Label "com.docker.compose.project"}}'
    projects = docker("ps", "-a", "--format", label).stdout.split()
    # An uninstall keeps the app's volumes, and this test deletes the volumes of its projects.
    projects += docker("volume", "ls", "--format", label).stdout.split()
    attached = docker("ps", "-a", "--filter", f"network={NETWORK}", "--format", "{{.Names}}").stdout.split()
    found = sorted({name for name in projects if name.startswith("hub-")} | set(attached))
    if found:
        names = ", ".join(found)
        pytest.fail(f"This Docker already has MeteorHub apps or their data ({names}). Use another or remove them.")


@pytest.fixture
def device_host(tmp_path: Path):
    """The device's Docker side: the local network the agent makes, the Modbus device, the data API."""
    _refuse_real_apps()
    run = f"hube2e{uuid.uuid4().hex[:6]}"
    out = tmp_path / "out"
    out.mkdir()
    out.chmod(0o777)
    wheels = tmp_path / "wheels"
    subprocess.run(
        ["python", "-m", "pip", "download", "-q", "--no-deps", "--only-binary=:all:", "--require-hashes",
         "-r", str(ASSETS / "requirements.txt"), "-d", str(wheels)],
        check=True,
    )
    projects: list[tuple[str, Path]] = []
    extra: list[str] = []

    def clean() -> None:
        docker("rm", "-f", f"{run}-sim", f"{run}-api", *extra, check=False)
        docker("network", "rm", NETWORK, check=False)

    def start(name: str, *args: str) -> None:
        """Another container on the device's local network (a simulator), removed after the test."""
        extra.append(f"{run}-{name}")
        docker("run", "-d", "--name", f"{run}-{name}", "--network", NETWORK, *args)

    clean()
    try:
        docker("network", "create", "--internal", "--label", "io.meteorcloud.local-bus=1", NETWORK)
        docker(
            "run", "-d", "--name", f"{run}-sim", "--network", NETWORK, "--network-alias", "modbus-sim",
            "-v", f"{wheels}:/wheels:ro", "-v", f"{ASSETS / 'modbus_sim.py'}:/sim.py:ro", PYTHON,
            "sh", "-c", "pip install -q --no-index --find-links /wheels pymodbus && exec python /sim.py",
        )
        docker(
            "run", "-d", "--name", f"{run}-api", "--network", NETWORK, "--network-alias", "data-api",
            "-e", f"EXPECTED_TOKEN={APP_TOKEN}",
            "-v", f"{out}:/out", "-v", f"{ASSETS / 'fake_data_api.py'}:/api.py:ro", PYTHON, "python", "/api.py",
        )
    except BaseException:
        clean()
        raise
    try:
        yield projects, out / "messages.jsonl", start
    finally:
        try:
            _print_logs(extra, projects)
        finally:
            for name, folder in reversed(projects):
                try:
                    docker("compose", "-p", name, "down", "-v", "--remove-orphans", cwd=folder, check=False)
                except subprocess.TimeoutExpired as err:
                    print(f"--- {name} was not removed: {err}")
            clean()


def _print_logs(extra: list[str], projects: list[tuple[str, Path]]) -> None:
    if os.environ.get("HUB_E2E_LOGS"):
        # Both streams: Telegraf and others log to stderr.
        for container in extra:
            logs = docker("logs", "--tail", "40", container, check=False)
            print(f"--- {container}\n{logs.stdout}{logs.stderr}")
        for name, folder in projects:
            state = docker("compose", "-p", name, "ps", "-a", cwd=folder, check=False)
            logs = docker("compose", "-p", name, "logs", "--no-color", "--tail", "80", cwd=folder, check=False)
            print(f"--- {name}\n{state.stdout}{state.stderr}{logs.stdout}{logs.stderr}")


def _install_and_run(client, db_session, object_storage, projects, tmp_path, monkeypatch, slug, values) -> None:
    """Install an app through the API, then do for each Deploy what the agent does: unpack the
    bundle, write .env and the app token override, compose up."""
    settings = get_settings()
    prefix = os.environ.get("HUB_E2E_IMAGE_PREFIX", "meteorcloud-test/")
    monkeypatch.setattr(settings, "hub_platform_image_prefix", prefix)
    monkeypatch.setattr(settings, "hub_platform_image_tag", os.environ.get("HUB_E2E_IMAGE_TAG", "e2e"))
    owner = create_user(db_session, email="owner@example.com")
    org, _ = create_org_with_owner(db_session, owner, slug="acme")
    headers = auth_header(client, "owner@example.com")
    # Home Assistant runs on the device's own network, which a device type must allow.
    kind = DeviceType(
        organization_id=org.id, name="Gateway", slug="gateway", capabilities={"stack": {"host_network": True}}
    )
    db_session.add(kind)
    db_session.flush()
    device = Device(
        organization_id=org.id,
        name="gateway-1",
        architecture="x86_64",
        device_type_id=kind.id,
        metadata_={"capabilities": CAPS},
    )
    db_session.add(device)
    db_session.commit()

    response = client.post(
        f"/api/v1/organizations/{org.id}/hub/apps/{slug}/install",
        headers=headers,
        json={"device_id": str(device.id), "values": values},
    )
    assert response.status_code == 201, response.text
    steps = response.json()["steps"]
    # meteor-bridge needs the broker, so the broker always comes first.
    needs = set(catalog()[slug].requires.apps)
    required = [app for app in ("mosquitto", "meteor-bridge") if app in needs or (needs and app == "mosquitto")]
    assert [step["app"] for step in steps] == [*required, slug]

    secrets = DeploymentSecrets(db_session, settings)
    token = tmp_path / "token"
    token.write_text(APP_TOKEN)
    token.chmod(0o644)
    for step in steps:
        artifact = db_session.get(Artifact, uuid.UUID(step["artifact_id"]))
        deployment = db_session.scalar(select(Deployment).where(Deployment.artifact_id == artifact.id))
        folder = tmp_path / artifact.name
        folder.mkdir()
        data = object_storage.objects[artifact.storage_key][0]
        if artifact.file_name.endswith(".zip"):
            zipfile.ZipFile(io.BytesIO(data)).extractall(folder)
        else:
            (folder / "compose.yaml").write_bytes(data)
        (folder / ".env").write_text(dotenv(secrets.values(deployment.id)))
        files = ["-f", "compose.yaml"]
        if (artifact.spec or {}).get("meteorcloud"):
            services = docker("compose", "-f", "compose.yaml", "config", "--services", cwd=folder).stdout.split()
            bound = {
                "environment": {
                    "METEORCLOUD_ENDPOINT": "http://data-api:8080",
                    "METEORCLOUD_TOKEN_FILE": TOKEN_PATH,
                    "METEORCLOUD_DEVICE_ID": str(device.id),
                    "METEORCLOUD_APP_ID": artifact.spec["meteorcloud"]["application"],
                },
                "volumes": [f"{token}:{TOKEN_PATH}:ro"],
            }
            (folder / "override.json").write_text(json.dumps({"services": dict.fromkeys(services, bound)}))
            files += ["-f", "override.json"]
        projects.append((artifact.name, folder))
        # Files of the bundle are read by the containers' own users (ChirpStack runs as nobody).
        for path in folder.rglob("*"):
            path.chmod(0o755 if path.is_dir() else 0o644)
        (folder / ".env").chmod(0o600)
        docker("compose", "-p", artifact.name, *files, "up", "-d", "--quiet-pull", cwd=folder)
        _wait_healthy(artifact.name, folder)


def _wait_healthy(project: str, folder: Path, seconds: int = 420) -> None:
    """Wait until every container runs and passes its own check, as the agent does before a Deploy counts."""
    deadline = time.monotonic() + seconds
    waiting = ["no container"]
    while time.monotonic() < deadline:
        lines = docker("compose", "-p", project, "ps", "-a", "--format", "json", cwd=folder).stdout.splitlines()
        rows = [json.loads(line) for line in lines]
        waiting = [
            f"{row['Service']}: {row['State']} {row['Health']}".strip()
            for row in rows
            if row["State"] != "running" or row["Health"] not in ("", "healthy")
        ]
        if rows and not waiting:
            return
        time.sleep(3)
    logs = docker("compose", "-p", project, "logs", "--no-color", "--tail", "60", cwd=folder, check=False)
    raise AssertionError(f"{project} did not become healthy ({', '.join(waiting)}):\n{logs.stdout}{logs.stderr}")


def _telemetry(
    messages_file: Path, stream: str, seconds: int = 240, names: frozenset[str] = frozenset()
) -> list[dict]:
    """The telemetry messages of one stream that reached the stand-in data API, once all these values are in them."""
    deadline = time.monotonic() + seconds
    found: list[dict] = []
    while time.monotonic() < deadline:
        if messages_file.exists():
            # Only whole lines: the stand-in API may be writing the last one.
            text = messages_file.read_text()
            lines = [json.loads(line) for line in text[: text.rfind("\n") + 1].splitlines() if line.strip()]
            found = [m for m in lines if m.get("kind") == "telemetry" and m.get("stream") == stream]
            if found and names <= {name for m in found for name in m["data"]["values"]}:
                return found
        time.sleep(3)
    return found


@pytest.mark.parametrize("slug", ["home-assistant", "influxdb", "node-red", "uptime-kuma"])
def test_app_installs_and_runs(
    slug: str,
    client: TestClient,
    db_session: Session,
    object_storage: InMemoryObjectStorage,
    device_host,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The apps without a test of their own below: healthy, and the web page answers."""
    projects, _, _ = device_host
    sample = json.loads((CATALOG_DIR / slug / "test" / "sample-config.json").read_text())
    _install_and_run(client, db_session, object_storage, projects, tmp_path, monkeypatch, slug, sample)
    web = catalog()[slug].web
    if web is None:
        return
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{web.port}/", timeout=20) as response:
            status = response.status
    except urllib.error.HTTPError as err:
        status = err.code
    assert status in (200, 401), f"the web page answered {status}"


def test_home_assistant_finds_zigbee_devices(
    client: TestClient,
    db_session: Session,
    object_storage: InMemoryObjectStorage,
    device_host,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """What Zigbee2MQTT announces on the local broker becomes a device in Home Assistant by itself."""
    projects, _, _ = device_host
    sample = json.loads((CATALOG_DIR / "home-assistant" / "test" / "sample-config.json").read_text())
    _install_and_run(client, db_session, object_storage, projects, tmp_path, monkeypatch, "home-assistant", sample)

    # The announcement as Zigbee2MQTT sends it, with Zigbee2MQTT's own login: its ACL is tested too.
    login = db_session.scalar(select(HubLocalLogin).where(HubLocalLogin.username == "z2m"))
    password = unseal(
        get_settings(), login.sealed_password, context=HubService._login_context(login.organization_id, "z2m")
    )
    announcement = {
        "name": "Temperature",
        "unique_id": "0x00158d0001_temperature_zigbee2mqtt",
        "state_topic": "zigbee2mqtt/Kitchen sensor",
        "value_template": "{{ value_json.temperature }}",
        "device": {"identifiers": ["zigbee2mqtt_0x00158d0001"], "name": "Kitchen sensor"},
    }
    docker(
        "exec", "hub-mosquitto-mosquitto-1", "mosquitto_pub", "-u", "z2m", "-P", password, "-r", "-q", "1",
        "-t", "homeassistant/sensor/0x00158d0001/temperature/config", "-m", json.dumps(announcement),
    )
    registry = ""
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline and "Kitchen sensor" not in registry:
        registry = docker(
            "exec", "hub-home-assistant-home-assistant-1", "cat", "/config/.storage/core.device_registry", check=False
        ).stdout
        time.sleep(3)
    assert "Kitchen sensor" in registry, "Home Assistant did not add the announced Zigbee device"


def test_modbus_values_reach_meteorcloud(
    client: TestClient,
    db_session: Session,
    object_storage: InMemoryObjectStorage,
    device_host,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    projects, messages_file, _ = device_host
    sample = json.loads((CATALOG_DIR / "thingsboard-gateway" / "test" / "sample-config.json").read_text())
    _install_and_run(client, db_session, object_storage, projects, tmp_path, monkeypatch, "thingsboard-gateway", sample)

    # The machine's stream: things.modbus.<segment of "Boiler 1">, its two values scaled as configured.
    telemetry = _telemetry(messages_file, "things.modbus.boiler-1-e493ff66")
    assert telemetry, "no Modbus values arrived at the data API"
    values = telemetry[-1]["data"]["values"]
    assert values["temperature"] == 21.5 and values["power"] == 1200


def test_lorawan_sensor_values_reach_meteorcloud(
    client: TestClient,
    db_session: Session,
    object_storage: InMemoryObjectStorage,
    device_host,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ChirpStack from MeteorHub with a simulated gateway and ABP sensor sending real LoRaWAN frames."""
    projects, messages_file, start = device_host
    sample = json.loads((CATALOG_DIR / "chirpstack" / "test" / "sample-config.json").read_text())
    _install_and_run(client, db_session, object_storage, projects, tmp_path, monkeypatch, "chirpstack", sample)

    wheels = tmp_path / "lorawan-wheels"
    subprocess.run(
        ["python", "-m", "pip", "download", "-q", "--no-deps", "--only-binary=:all:", "--require-hashes",
         "--platform", "any", "--implementation", "py", "--python-version", "3.13",
         "-r", str(ASSETS / "requirements-lorawan.txt"), "-d", str(wheels)],
        check=True,
    )
    start(
        "lorawan",
        "-e", f"CHIRPSTACK_PASSWORD={sample['web_password']}", "-e", "UPLINKS=8",
        "-v", f"{wheels}:/wheels:ro", "-v", f"{ASSETS / 'lorawan_sim.py'}:/sim.py:ro", PYTHON,
        "sh", "-c", "pip install -q --no-index --no-deps --find-links /wheels chirpstack-api protobuf "
        "googleapis-common-protos && exec python -W ignore /sim.py",
    )

    # The sensor's stream: things.lorawan.<DevEUI>, with what its decoder returned and the radio details.
    telemetry = _telemetry(messages_file, "things.lorawan.70b3d57ed0000001", seconds=360)
    assert telemetry, "no LoRaWAN readings arrived at the data API"
    data = telemetry[-1]["data"]
    assert data["thing"]["key"] == "lorawan:70b3d57ed0000001" and data["thing"]["name"] == "cold-room-1"
    assert set(data["values"]) == {"temperature", "humidity"} and 4 < data["values"]["temperature"] < 5
    assert data["link"]["rssi"] == -57 and data["link"]["gateway_id"] == "0016c001ff10a001"
    # Healthy only once the admin password is set and the API is open (files/start.sh).
    deadline = time.monotonic() + 60
    health = ""
    while time.monotonic() < deadline and health != "healthy":
        health = docker(
            "inspect", "-f", "{{.State.Health.Status}}", "hub-chirpstack-chirpstack-1", check=False
        ).stdout.strip()
        time.sleep(2)
    assert health == "healthy"


def test_opcua_values_reach_meteorcloud(
    client: TestClient,
    db_session: Session,
    object_storage: InMemoryObjectStorage,
    device_host,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Telegraf from MeteorHub reading a simulated OPC UA PLC."""
    projects, messages_file, start = device_host
    start("opcplc", "--network-alias", "opcplc", OPC_PLC, "--pn=50000", "--autoaccept", "--unsecuretransport")
    sample = json.loads((CATALOG_DIR / "telegraf" / "test" / "sample-config.json").read_text())
    sample |= {"system": "off", "history": "off"}
    _install_and_run(client, db_session, object_storage, projects, tmp_path, monkeypatch, "telegraf", sample)

    # The machine's stream: things.opcua.<name>, one value per node of the form.
    wanted = frozenset({"step_up", "alternating", "random"})
    telemetry = _telemetry(messages_file, "things.opcua.press-7-d62b4951", names=wanted)
    assert telemetry, "no OPC UA readings arrived at the data API"
    names: set[str] = set()
    for message in telemetry:
        assert message["data"]["thing"]["key"] == "opcua:Press 7"
        names |= set(message["data"]["values"])
    assert wanted <= names


def test_frigate_signs_in_with_the_install_forms_password(
    client: TestClient,
    db_session: Session,
    object_storage: InMemoryObjectStorage,
    device_host,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Frigate from MeteorHub (no camera reachable): its admin login is the form's password."""
    projects, _, _ = device_host
    sample = json.loads((CATALOG_DIR / "frigate" / "test" / "sample-config.json").read_text())
    _install_and_run(client, db_session, object_storage, projects, tmp_path, monkeypatch, "frigate", sample)

    def login(password: str) -> int:
        request = urllib.request.Request(
            "http://127.0.0.1:8971/api/login",
            data=json.dumps({"user": "admin", "password": password}).encode(),
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.status
        except urllib.error.HTTPError as err:
            return err.code
        except OSError:
            return 0

    # Frigate starts with a random password; files/meteor_owner.py sets the form's.
    deadline = time.monotonic() + 420
    status = 0
    while time.monotonic() < deadline and status != 200:
        status = login(sample["web_password"])
        time.sleep(5)
    assert status == 200, "admin could not sign in with the install form's password"
    assert login("not-the-password-1") in (400, 401)
