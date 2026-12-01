"""Deployable artifacts for tests (issue #165: Deploys install artifact versions)."""

from __future__ import annotations

import json
from typing import Any

from fastapi.testclient import TestClient

UNIT = b"[Unit]\nDescription=Test\n[Service]\nExecStart=/bin/true\n"


def make_artifact(
    client: TestClient,
    org_id: Any,
    headers: dict,
    *,
    name: str,
    version: str = "1.0.0",
    kind: str = "systemd",
    spec: dict[str, Any] | None = None,
    based_on: str | None = None,
) -> dict:
    """An artifact version a Deploy can install, as the API returns it.

    A docker spec with ``image`` makes an external image artifact (the image is its content,
    the rest of the spec its install defaults). Other kinds upload a small file. ``based_on``
    makes a new version of that artifact with this spec.
    """
    spec = dict(spec or {})
    if based_on is not None:
        response = client.post(
            f"/api/v1/organizations/{org_id}/artifacts/{based_on}/versions",
            headers=headers,
            json={"version": version, "spec": spec},
        )
    elif kind == "docker" and spec.get("image"):
        image = spec.pop("image")
        spec.pop("registry", None)
        digest = spec.pop("image_digest", None)
        body: dict[str, Any] = {"image": image, "name": name, "version": version, "spec": spec}
        if digest:
            body["image_digest"] = digest
        response = client.post(f"/api/v1/organizations/{org_id}/artifacts/images", headers=headers, json=body)
    elif kind == "docker_compose":
        # Compose artifacts are stacks: the control plane writes the file from services.
        body = {"name": name, "version": version, "services": [{"name": "web", "image": "nginx:alpine"}], **spec}
        response = client.post(f"/api/v1/organizations/{org_id}/artifacts/stacks", headers=headers, json=body)
        assert response.status_code == 201, response.text
        return response.json()["artifact"]
    else:
        response = client.post(
            f"/api/v1/organizations/{org_id}/artifacts",
            headers=headers,
            data={"name": name, "version": version, "kind": kind, "spec": json.dumps(spec)},
            files={"file": (f"{name}.bin", UNIT, "application/octet-stream")},
        )
    assert response.status_code == 201, response.text
    return response.json()


def deploy(
    client: TestClient, org_id: Any, headers: dict, artifact: dict | str, device_ids: list[str], **extra: Any
) -> dict:
    """Deploy an artifact version to devices; asserts it was created."""
    artifact_id = artifact if isinstance(artifact, str) else artifact["id"]
    response = client.post(
        f"/api/v1/organizations/{org_id}/deployments",
        headers=headers,
        json={"artifact_id": artifact_id, "target": {"device_ids": device_ids}, **extra},
    )
    assert response.status_code == 201, response.text
    return response.json()


def desired(client: TestClient, device_headers: dict, workload_key: str | None = None) -> dict:
    """The device's desired item (the first, or the one for ``workload_key``)."""
    items = client.get("/api/v1/agent/software", headers=device_headers).json()
    for item in items:
        if workload_key is None or item["workload_key"] == workload_key:
            return item
    raise AssertionError(f"no desired software {workload_key!r} in {items}")


def current_deployment(client: TestClient, device_token: str, workload_key: str | None = None) -> str:
    """The Deploy the device should run now, as an agent reports it in installed_deployment_id."""
    return desired(client, {"Authorization": f"Bearer {device_token}"}, workload_key)["deployment_id"]
