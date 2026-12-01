"""Workload kinds: what a device installs from an artifact, and the settings each one takes.

The spec models and port helpers live in ``app.artifacts.kinds``; an artifact keeps its install
defaults there, and a deploy merges its own settings on top (``effective_spec``).
"""

from __future__ import annotations

import enum
from typing import Any

from app.artifacts.kinds import (  # noqa: F401  (re-exported for deployment code)
    OS_WORKLOAD_KEY,
    SPEC_MODELS,
    ArtifactKind,
    DockerComposeSpec,
    DockerResources,
    DockerSpec,
    HealthCheck,
    HostPortBinding,
    MeteorCloudBinding,
    OsUpdateSpec,
    SystemdSpec,
    docker_host_ports,
    normalize_spec,
    version_tuple,
)
from app.core.exceptions import ValidationAppError


class WorkloadKind(enum.StrEnum):
    SYSTEMD = "systemd"
    DOCKER = "docker"
    DOCKER_COMPOSE = "docker_compose"
    # The whole root filesystem, A/B (docs/fleet/os-updates.md). One per device: workload "os".
    OS_UPDATE = "os_update"


# The same strings: an artifact of one of these kinds is deployable.
DEPLOYABLE_ARTIFACT_KINDS: dict[ArtifactKind, WorkloadKind] = {
    ArtifactKind.SYSTEMD: WorkloadKind.SYSTEMD,
    ArtifactKind.DOCKER: WorkloadKind.DOCKER,
    ArtifactKind.DOCKER_COMPOSE: WorkloadKind.DOCKER_COMPOSE,
    ArtifactKind.OS_UPDATE: WorkloadKind.OS_UPDATE,
}


def validate_workload_spec(kind: WorkloadKind, spec: dict[str, Any]) -> dict[str, Any]:
    """Validate and normalize the settings a device installs with.

    Raise ValidationAppError (invalid_deploy_spec) when the spec does not match the kind.
    """
    try:
        validated = normalize_spec(SPEC_MODELS[ArtifactKind(kind.value)], spec)
    except Exception as exc:
        raise ValidationAppError("invalid_deploy_spec", f"Invalid {kind.value} settings: {exc}") from exc
    if kind != WorkloadKind.OS_UPDATE and workload_key_from_spec(kind, validated) == OS_WORKLOAD_KEY:
        raise ValidationAppError(
            "invalid_deploy_spec", f"{OS_WORKLOAD_KEY!r} is reserved for OS updates; choose another name."
        )
    return validated


def workload_key_from_spec(kind: WorkloadKind | str, spec: dict[str, Any]) -> str:
    """Stable per-device workload key derived from the install spec."""
    value = kind.value if isinstance(kind, WorkloadKind) else str(kind)
    if value == WorkloadKind.OS_UPDATE.value:
        return OS_WORKLOAD_KEY
    if value == WorkloadKind.SYSTEMD.value:
        return str(spec["unit_name"])
    if value == WorkloadKind.DOCKER.value:
        return str(spec["container_name"])
    return str(spec["project_name"])
