"""What a Deploy installs: an artifact version with its install defaults and the Deploy's overrides.

``effective_spec`` is computed once when the Deploy is created and stored on it. It is what each
device's desired software carries and is signed with, and what a rollback goes back to.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from app.artifacts.app_page import setting_defaults
from app.artifacts.kinds import ArtifactSource, default_unit_name
from app.artifacts.models import Artifact
from app.core.exceptions import ValidationAppError
from app.deployments.kinds import (
    DEPLOYABLE_ARTIFACT_KINDS,
    WorkloadKind,
    validate_workload_spec,
    workload_key_from_spec,
)

# What the software is: it comes from the artifact, and a Deploy cannot change it.
# local_bus says what the rendered Compose file uses, so it is content too.
CONTENT_FIELDS = frozenset({"image", "image_digest", "registry", "registry_images", "services", "files", "local_bus"})
# An OS update's engine and the name it boots as describe the image itself.
OS_CONTENT_FIELDS = CONTENT_FIELDS | {"engine", "artifact_name"}

_NAME_CHARS = re.compile(r"[^a-z0-9_.-]+")


@dataclass(frozen=True)
class Install:
    """A workload as a device installs it."""

    kind: WorkloadKind
    spec: dict[str, Any]
    workload_key: str
    # "web 1.4", for messages.
    label: str
    # The artifact's name, for suggested public addresses.
    app_name: str


def default_workload_name(artifact_name: str) -> str:
    """A container or project name from the artifact's name: ``team/web`` → ``web``."""
    last = artifact_name.rsplit("/", 1)[-1].lower()
    name = _NAME_CHARS.sub("-", last).strip("-_.")[:63].strip("-_.")
    return name or "app"


def workload_kind(artifact: Artifact) -> WorkloadKind:
    """The workload kind of a deployable artifact; 422 for flashable OS images."""
    kind = DEPLOYABLE_ARTIFACT_KINDS.get(artifact.kind)
    if kind is None:
        raise ValidationAppError(
            "artifact_not_deployable",
            f"A {artifact.kind.value} artifact is not installed as a workload. Deploy a docker, "
            "docker_compose, systemd or os_update artifact.",
        )
    return kind


def effective_spec(artifact: Artifact, overrides: dict[str, Any], secret_names: list[str]) -> dict[str, Any]:
    """The artifact's install defaults with the overrides on top, its image pinned, validated.

    Raise ValidationAppError when an override would change what the software is, or when the
    result does not fit the kind (for example a systemd artifact without a unit name).
    """
    kind = workload_kind(artifact)
    content = sorted((OS_CONTENT_FIELDS if kind == WorkloadKind.OS_UPDATE else CONTENT_FIELDS) & overrides.keys())
    if content:
        raise ValidationAppError(
            "override_not_allowed",
            f"{', '.join(content)} come from the artifact. Deploy another artifact version to change them.",
        )
    if "secret_env" in overrides:
        raise ValidationAppError("override_not_allowed", "Give secret values in secrets, not secret_env.")
    if (
        kind == WorkloadKind.SYSTEMD
        and not (artifact.spec or {}).get("files")
        and (artifact.file_name or "").lower().endswith(".zip")
    ):
        # Stored before the server read bundles: the device would get the zip as the unit file.
        raise ValidationAppError(
            "artifact_not_a_bundle",
            f"{artifact.name} {artifact.version} was uploaded before this server could read zip bundles, so it "
            "holds the zip as the unit file. Upload the zip again as a new version and deploy that.",
        )
    if kind == WorkloadKind.SYSTEMD and (artifact.spec or {}).get("files"):
        unit = (artifact.spec or {}).get("unit_name")
        if overrides.get("unit_name", unit) != unit:
            # The bundle's unit is in its zip under this name, and its files under /opt/meteor/apps/<name>.
            raise ValidationAppError(
                "override_not_allowed",
                f"unit_name comes from this bundle ({unit}). Upload it again to name the unit otherwise.",
            )
    spec: dict[str, Any] = {**(artifact.spec or {}), **overrides}
    if kind == WorkloadKind.DOCKER:
        spec.setdefault("container_name", default_workload_name(artifact.name))
        if artifact.source != ArtifactSource.FILE:
            spec["image"] = artifact.image_ref
            spec.pop("image_digest", None)
            if artifact.image_digest:
                spec["image_digest"] = artifact.image_digest
            if artifact.source == ArtifactSource.REGISTRY_IMAGE:
                spec["registry"] = "meteorcloud"
    elif kind == WorkloadKind.SYSTEMD and not spec.get("unit_name"):
        # Uploaded before unit names were set at upload.
        spec["unit_name"] = default_unit_name(artifact.file_name, artifact.name)
    elif kind == WorkloadKind.DOCKER_COMPOSE:
        spec.setdefault("project_name", default_workload_name(artifact.name))
        # A stack's services are already in its rendered Compose file (the artifact's content). Its
        # files list stays: the agent checks each unpacked file against it.
        spec.pop("services", None)
    elif kind == WorkloadKind.OS_UPDATE:
        _os_update_source(artifact, spec)
    if kind in (WorkloadKind.DOCKER, WorkloadKind.DOCKER_COMPOSE) and "env" not in overrides:
        # The defaults of the labelled settings. A Deploy with its own env gives all of it.
        defaults = {name: value for name, value in setting_defaults(artifact).items() if name not in secret_names}
        if defaults:
            spec["env"] = {**(spec.get("env") or {}), **defaults}
    # A stack names the secrets its file needs; a Deploy must give each of them.
    declared = sorted((artifact.spec or {}).get("secret_env") or []) if kind == WorkloadKind.DOCKER_COMPOSE else []
    missing = sorted(set(declared) - set(secret_names))
    if missing:
        raise ValidationAppError(
            "secrets_missing", f"This stack needs secret values for {', '.join(missing)}. Give them in secrets."
        )
    if secret_names:
        if kind in (WorkloadKind.SYSTEMD, WorkloadKind.OS_UPDATE):
            raise ValidationAppError("secrets_not_supported", "Secrets are supported for containers and stacks only.")
        clash = sorted(set(secret_names) & set((spec.get("env") or {}).keys()))
        if clash:
            raise ValidationAppError("invalid_deploy_spec", f"{', '.join(clash)} is set in env and in secrets.")
        spec["secret_env"] = sorted(secret_names)
    else:
        spec.pop("secret_env", None)
    return validate_workload_spec(kind, spec)


def own_settings(artifact: Artifact, overrides: dict[str, Any]) -> dict[str, Any]:
    """The overrides that differ from the artifact's defaults. Redeploying an app stores all its settings."""
    try:
        defaults = effective_spec(artifact, {}, sorted((artifact.spec or {}).get("secret_env") or []))
    except ValidationAppError:
        return dict(overrides)
    # An empty setting and one that is not there are the same.
    return {name: value for name, value in overrides.items() if (value or None) != (defaults.get(name) or None)}


def _os_update_source(artifact: Artifact, spec: dict[str, Any]) -> None:
    """Check that the engine fits where the update is; a Kairos image goes into the spec."""
    if not spec.get("artifact_name"):
        raise ValidationAppError(
            "invalid_deploy_spec",
            "This OS update has no artifact_name. Create a version whose settings give the name it boots as.",
        )
    if spec.get("engine", "mender") == "kairos":
        if artifact.source != ArtifactSource.REGISTRY_IMAGE or not artifact.image_ref:
            raise ValidationAppError(
                "invalid_deploy_spec",
                "A Kairos OS update is an image in this platform's container registry.",
            )
        spec["image"] = artifact.image_ref
        spec["registry"] = "meteorcloud"
        if artifact.image_digest:
            spec["image_digest"] = artifact.image_digest
        return
    if artifact.source != ArtifactSource.FILE:
        raise ValidationAppError("invalid_deploy_spec", "A Mender OS update is an uploaded .mender file.")


def install_of(artifact: Artifact, kind: WorkloadKind, spec: dict[str, Any]) -> Install:
    return Install(
        kind=kind,
        spec=spec,
        workload_key=workload_key_from_spec(kind, spec),
        label=f"{artifact.name} {artifact.version}",
        app_name=default_workload_name(artifact.name),
    )
