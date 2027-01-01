"""Stacks: Compose files the control plane renders from the stack builder's services.

A stack is a ``docker_compose`` artifact whose spec has ``services``. Devices get the
rendered file exactly as they get an uploaded one (in a zip with the stack's files when it has
any, app/artifacts/stack_bundles.py): images
of this platform's registry are listed in ``registry_images`` (pulled by digest and tagged
with the name the file uses), other images are written as ``name:tag@sha256:…``.

The file is YAML written here, with every string double-quoted, so the same spec always
renders the same bytes (and the same SHA-256) without a YAML library.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from app.artifacts.kinds import unmounted_files

# Environment variable names that usually hold a secret.
_SECRET_NAME = re.compile(r"PASSWORD|PASSWD|PASSPHRASE|SECRET|TOKEN|API_?KEY|PRIVATE_?KEY|ACCESS_?KEY|CREDENTIAL")
# A ${VAR} reference is filled in on the device, not a value written into the stack. ${VAR:?message}
# and an empty ${VAR:-} hold no value; ${VAR:-fallback} writes the fallback into the stack.
_REFERENCE = re.compile(r"^\$\{[A-Za-z_][A-Za-z0-9_]*(:?\?[^}]*|:?-)?\}$")
_PLAIN_KEY = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]*$")
# Plain YAML words that would not read back as the string they are.
_YAML_WORDS = {"y", "n", "yes", "no", "on", "off", "true", "false", "null", "~"}

COMPOSE_FILE_NAME = "compose.yaml"
COMPOSE_CONTENT_TYPE = "application/yaml"


@dataclass(frozen=True)
class StackWarning:
    """Something worth a second look that does not stop the save."""

    code: str
    message: str
    service: str | None = None
    field: str | None = None


def secret_warnings(spec: dict[str, Any]) -> list[StackWarning]:
    """Environment values that look like secrets written in plain text."""
    found: list[StackWarning] = []

    def check(env: dict[str, str], service: str | None) -> None:
        for name, value in sorted(env.items()):
            if value and _SECRET_NAME.search(name.upper()) and not _REFERENCE.fullmatch(value.strip()):
                where = f"{service}: " if service else ""
                found.append(
                    StackWarning(
                        code="plain_text_secret",
                        message=f"{where}{name} looks like a secret stored in plain text in the stack.",
                        service=service,
                        field=f"environment.{name}" if service else f"env.{name}",
                    )
                )

    check(spec.get("env") or {}, None)
    for service in spec.get("services") or []:
        check(service.get("environment") or {}, service["name"])
    return found


def host_network_warnings(spec: dict[str, Any]) -> list[StackWarning]:
    """Services on the device's network, which the others cannot reach by service name."""
    return [
        StackWarning(
            code="host_network",
            message=f"{service['name']} uses the device's network: other services reach it at the "
            "device's address, not by its name.",
            service=service["name"],
            field="network_mode",
        )
        for service in spec.get("services") or []
        if service.get("network_mode") == "host" and len(spec.get("services") or []) > 1
    ]


def unmounted_file_warnings(spec: dict[str, Any]) -> list[StackWarning]:
    """Files of the stack that no service mounts: shipped to devices but never used."""
    paths = {str(item["path"]) for item in spec.get("files") or []}
    return [
        StackWarning(
            code="unused_file",
            message=f"{path} is not mounted into any service: devices get it, but nothing reads it.",
            field=f"files.{path}",
        )
        for path in unmounted_files(spec.get("services") or [], paths)
    ]


def _duration(seconds: int) -> str:
    return f"{seconds}s"


def _compose_image(service: dict[str, Any], registry_names: set[str]) -> str:
    image = str(service["image"])
    digest = service.get("image_digest")
    if image in registry_names or not digest:
        # Registry images are pulled by digest and tagged with this name by the agent.
        return image
    return f"{image.split('@', 1)[0]}@{digest}"


def compose_document(spec: dict[str, Any]) -> dict[str, Any]:
    """The Compose file of a stack spec as a dict, in a fixed order."""
    registry_names = {str(entry).split("@", 1)[0] for entry in spec.get("registry_images") or []}
    services: dict[str, Any] = {}
    volumes: set[str] = set()
    networks: set[str] = set()
    for service in spec.get("services") or []:
        out: dict[str, Any] = {"image": _compose_image(service, registry_names)}
        if service.get("entrypoint") is not None:
            out["entrypoint"] = list(service["entrypoint"])
        if service.get("command") is not None:
            out["command"] = list(service["command"])
        if service.get("environment"):
            out["environment"] = {name: str(value) for name, value in sorted(service["environment"].items())}
        if service.get("ports"):
            out["ports"] = list(service["ports"])
        if service.get("expose"):
            out["expose"] = list(service["expose"])
        if service.get("volumes") or service.get("files") or service.get("binds"):
            # Named volumes, then the stack's own files ("./nginx.conf:…"), then host paths.
            out["volumes"] = (
                list(service.get("volumes") or []) + list(service.get("files") or []) + list(service.get("binds") or [])
            )
            volumes.update(entry.split(":", 1)[0] for entry in service.get("volumes") or [])
        if service.get("devices"):
            out["devices"] = list(service["devices"])
        if service.get("network_mode"):
            out["network_mode"] = service["network_mode"]
        if service.get("privileged"):
            out["privileged"] = True
        if service.get("shm_size_mb"):
            out["shm_size"] = f"{int(service['shm_size_mb'])}m"
        if service.get("depends_on"):
            out["depends_on"] = {
                name: {"condition": condition} for name, condition in sorted(service["depends_on"].items())
            }
        out["restart"] = service.get("restart") or "unless-stopped"
        check = service.get("healthcheck")
        if check:
            health: dict[str, Any] = {"test": list(check["test"])}
            for field, key in (
                ("interval_seconds", "interval"),
                ("timeout_seconds", "timeout"),
                ("start_period_seconds", "start_period"),
            ):
                if check.get(field) is not None:
                    health[key] = _duration(int(check[field]))
            if check.get("retries") is not None:
                health["retries"] = int(check["retries"])
            out["healthcheck"] = health
        resources = service.get("resources") or {}
        limits: dict[str, Any] = {}
        if resources.get("cpu_millis"):
            limits["cpus"] = f"{int(resources['cpu_millis']) / 1000:g}"
        if resources.get("memory_mb"):
            limits["memory"] = f"{int(resources['memory_mb'])}M"
        if limits:
            out["deploy"] = {"resources": {"limits": limits}}
        if service.get("networks"):
            out["networks"] = list(service["networks"])
            networks.update(service["networks"])
        services[service["name"]] = out
    document: dict[str, Any] = {"services": services}
    if volumes:
        document["volumes"] = {name: {} for name in sorted(volumes)}
    if networks:
        document["networks"] = {name: {} for name in sorted(networks)}
    return document


def _key(text: str) -> str:
    if _PLAIN_KEY.fullmatch(text) and text.lower() not in _YAML_WORDS:
        return text
    return json.dumps(text, ensure_ascii=False)


def _scalar(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if value is None:
        return "null"
    return json.dumps(str(value), ensure_ascii=False)


def _lines(value: Any, indent: int) -> list[str]:
    pad = "  " * indent
    lines: list[str] = []
    if isinstance(value, dict):
        for key, item in value.items():
            if isinstance(item, dict) and item:
                lines.append(f"{pad}{_key(str(key))}:")
                lines.extend(_lines(item, indent + 1))
            elif isinstance(item, list) and item:
                lines.append(f"{pad}{_key(str(key))}:")
                lines.extend(_lines(item, indent + 1))
            elif isinstance(item, dict):
                lines.append(f"{pad}{_key(str(key))}: {{}}")
            elif isinstance(item, list):
                lines.append(f"{pad}{_key(str(key))}: []")
            else:
                lines.append(f"{pad}{_key(str(key))}: {_scalar(item)}")
        return lines
    for item in value:
        if isinstance(item, (dict, list)) and item:
            nested = _lines(item, indent + 1)
            lines.append(f"{pad}- {nested[0].lstrip()}")
            lines.extend(nested[1:])
        else:
            lines.append(f"{pad}- {_scalar(item)}")
    return lines


def to_yaml(document: dict[str, Any]) -> str:
    """Block-style YAML with double-quoted strings: deterministic and read back unchanged."""
    return "\n".join(_lines(document, 0)) + "\n"


def render_compose(spec: dict[str, Any]) -> str:
    """The Compose file devices run for a stack spec."""
    return to_yaml(compose_document(spec))
