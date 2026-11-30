"""Release kind registry: which artifact kinds and specs each release kind accepts.

The spec models and port helpers live in ``app.artifacts.kinds`` (artifacts carry the
install spec now, issue #165); they are imported here for the release code that has
not moved yet.
"""

from __future__ import annotations

import enum
from typing import Any

from app.artifacts.kinds import (  # noqa: F401  (re-exported for release and deployment code)
    SPEC_MODELS,
    ArtifactKind,
    DockerComposeSpec,
    DockerResources,
    DockerSpec,
    HealthCheck,
    HostPortBinding,
    MeteorCloudBinding,
    SystemdSpec,
    docker_host_ports,
    normalize_spec,
)
from app.core.exceptions import ValidationAppError


class ReleaseKind(enum.StrEnum):
    SYSTEMD = "systemd"
    DOCKER = "docker"
    DOCKER_COMPOSE = "docker_compose"


# Artifact kind required for each release kind. docker may omit an artifact when pulling by image.
REQUIRED_ARTIFACT_KIND: dict[ReleaseKind, ArtifactKind] = {
    ReleaseKind.SYSTEMD: ArtifactKind.SYSTEMD,
    ReleaseKind.DOCKER: ArtifactKind.DOCKER,
    ReleaseKind.DOCKER_COMPOSE: ArtifactKind.DOCKER_COMPOSE,
}


def validate_release_spec(kind: ReleaseKind, spec: dict[str, Any]) -> dict[str, Any]:
    """Validate and normalize kind-specific install config.

    Raise ValidationAppError when the spec does not match the kind.
    """
    try:
        return normalize_spec(SPEC_MODELS[REQUIRED_ARTIFACT_KIND[kind]], spec)
    except Exception as exc:
        raise ValidationAppError(
            "invalid_release_spec",
            f"Invalid {kind.value} release spec: {exc}",
        ) from exc


def validate_artifact_for_kind(
    *,
    kind: ReleaseKind,
    artifact_kind: ArtifactKind | None,
    artifact_id: Any,
    spec: dict[str, Any],
) -> None:
    """Enforce artifact presence and kind rules for a release kind.

    Raise ValidationAppError when the combination is invalid.
    """
    required = REQUIRED_ARTIFACT_KIND[kind]
    if kind == ReleaseKind.DOCKER:
        has_image = bool(spec.get("image"))
        has_artifact = artifact_id is not None
        if spec.get("registry") and (has_artifact or not has_image):
            raise ValidationAppError(
                "invalid_release_spec",
                "A release from the container registry needs an image name and no artifact.",
            )
        if not has_image and not has_artifact:
            raise ValidationAppError(
                "invalid_release_spec",
                "A docker release needs either an image name or a docker artifact tarball.",
            )
        if has_artifact and artifact_kind is not None and artifact_kind != ArtifactKind.DOCKER:
            raise ValidationAppError(
                "artifact_type_mismatch",
                f"A docker release requires a docker artifact, not {artifact_kind.value}.",
            )
        return

    if artifact_id is None or artifact_kind is None:
        raise ValidationAppError(
            "artifact_required",
            f"A {kind.value} release requires an artifact.",
        )
    if artifact_kind != required:
        raise ValidationAppError(
            "artifact_type_mismatch",
            f"A {kind.value} release requires a {required.value} artifact, not {artifact_kind.value}.",
        )


def workload_key_from_spec(kind: ReleaseKind, spec: dict[str, Any]) -> str:
    """Stable per-device workload key derived from the install spec."""
    if kind == ReleaseKind.SYSTEMD:
        return str(spec["unit_name"])
    if kind == ReleaseKind.DOCKER:
        return str(spec["container_name"])
    return str(spec["project_name"])
