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
import uuid
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.artifacts.models import Artifact
from app.core.config import get_settings
from app.deployments.models import Deployment
from app.deployments.secrets import DeploymentSecrets
from app.devices.models import Device
from app.hub.catalog import CATALOG_DIR
from tests.conftest import auth_header, create_org_with_owner, create_user
from tests.storage import InMemoryObjectStorage

pytestmark = pytest.mark.skipif(os.environ.get("HUB_E2E") != "1", reason="needs Docker: make hub-e2e")

ASSETS = Path(__file__).resolve().parents[3] / "tests" / "hub-e2e"
PYTHON = "python:3.13-alpine@sha256:2dafa4c95926379dcc636436837cce19e084c7c42cf65f141e011529febca06e"
NETWORK = "meteor-local"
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


@pytest.fixture
def device_host(tmp_path: Path):
    """The device's Docker side: the local network the agent makes, the Modbus device, the data API."""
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

    def clean() -> None:
        docker("rm", "-f", f"{run}-sim", f"{run}-api", check=False)
        docker("network", "rm", NETWORK, check=False)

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
            "-v", f"{out}:/out", "-v", f"{ASSETS / 'fake_data_api.py'}:/api.py:ro", PYTHON, "python", "/api.py",
        )
    except BaseException:
        clean()
        raise
    yield projects, out / "messages.jsonl"
    for name, folder in reversed(projects):
        if os.environ.get("HUB_E2E_LOGS"):
            print(docker("compose", "-p", name, "logs", "--no-color", "--tail", "80", cwd=folder, check=False).stdout)
        docker("compose", "-p", name, "down", "-v", "--remove-orphans", cwd=folder, check=False)
    clean()


def test_modbus_values_reach_meteorcloud(
    client: TestClient,
    db_session: Session,
    object_storage: InMemoryObjectStorage,
    device_host,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    projects, messages_file = device_host
    settings = get_settings()
    prefix = os.environ.get("HUB_E2E_IMAGE_PREFIX", "meteorcloud-test/")
    monkeypatch.setattr(settings, "hub_platform_image_prefix", prefix)
    monkeypatch.setattr(settings, "hub_platform_image_tag", os.environ.get("HUB_E2E_IMAGE_TAG", "e2e"))
    owner = create_user(db_session, email="owner@example.com")
    org, _ = create_org_with_owner(db_session, owner, slug="acme")
    headers = auth_header(client, "owner@example.com")
    device = Device(organization_id=org.id, name="gateway-1", architecture="x86_64", metadata_={"capabilities": CAPS})
    db_session.add(device)
    db_session.commit()

    sample = json.loads((CATALOG_DIR / "thingsboard-gateway" / "test" / "sample-config.json").read_text())
    response = client.post(
        f"/api/v1/organizations/{org.id}/hub/apps/thingsboard-gateway/install",
        headers=headers,
        json={"device_id": str(device.id), "values": sample},
    )
    assert response.status_code == 201, response.text
    steps = response.json()["steps"]
    assert [step["app"] for step in steps] == ["mosquitto", "meteor-bridge", "thingsboard-gateway"]

    # What the agent does for each Deploy: unpack the bundle, write .env and the app token override, compose up.
    secrets = DeploymentSecrets(db_session, settings)
    token = tmp_path / "token"
    token.write_text("mca_e2e")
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
        docker("compose", "-p", artifact.name, *files, "up", "-d", "--quiet-pull", cwd=folder)

    # The machine's stream: things.modbus.<segment of "Boiler 1">, its two values scaled as configured.
    deadline = time.monotonic() + 240
    telemetry: list[dict] = []
    while time.monotonic() < deadline:
        if messages_file.exists():
            # Only whole lines: the stand-in API may be writing the last one.
            text = messages_file.read_text()
            lines = [json.loads(line) for line in text[: text.rfind("\n") + 1].splitlines() if line.strip()]
            telemetry = [m for m in lines if m.get("kind") == "telemetry" and m.get("stream", "").startswith("things.")]
            if telemetry:
                break
        time.sleep(3)
    assert telemetry, "no Modbus values arrived at the data API"
    message = telemetry[-1]
    assert message["stream"] == "things.modbus.boiler-1-e493ff66"
    payload = json.dumps(message)
    assert "21.5" in payload and "1200" in payload
