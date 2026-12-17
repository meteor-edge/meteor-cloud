"""Agent-reported capabilities (contracts/device-agent-v1.md, "Capabilities").

The heartbeat carries ``capabilities``: runtime booleans, and since v1 (additive)
``actions``, ``deploy_kinds`` and ``modules`` (the Go agent's module health). The
server stores the object as sent so unknown keys survive, but the three lists it
reads are cleaned first: a malformed value never fails a heartbeat (that would
take the device offline), it is dropped or cut to size instead.
"""

from __future__ import annotations

from typing import Any

MODULE_STATES = frozenset({"running", "starting", "waiting", "failed", "parked", "stopped"})
_MAX_KINDS = 64
_MAX_MODULES = 64
_MAX_NAME = 64
_MAX_ERROR = 500
_MAX_UNSUPPORTED = 32
_MAX_REASON = 200
_MAX_BOARD = 32


def _kinds(value: Any) -> list[str] | None:
    if not isinstance(value, list):
        return None
    out: list[str] = []
    for item in value:
        if isinstance(item, str) and 0 < len(item) <= _MAX_NAME and item not in out:
            out.append(item)
        if len(out) >= _MAX_KINDS:
            break
    return out


def _module(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    state = value.get("state")
    if not isinstance(state, str) or state not in MODULE_STATES:
        return None
    out: dict[str, Any] = {"state": state}
    restarts = value.get("restarts")
    if isinstance(restarts, int) and not isinstance(restarts, bool) and restarts >= 0:
        out["restarts"] = restarts
    error = value.get("last_error")
    if isinstance(error, str) and error:
        out["last_error"] = error[:_MAX_ERROR]
    since = value.get("since")
    if isinstance(since, str) and len(since) <= _MAX_NAME:
        out["since"] = since
    return out


def _modules(value: Any) -> dict[str, dict[str, Any]] | None:
    if not isinstance(value, dict):
        return None
    out: dict[str, dict[str, Any]] = {}
    for name in sorted(value):
        if not isinstance(name, str) or not 0 < len(name) <= _MAX_NAME:
            continue
        health = _module(value[name])
        if health is not None:
            out[name] = health
        if len(out) >= _MAX_MODULES:
            break
    return out


_OS_STRINGS = ("engine", "engine_version", "device_type", "booted", "version", "active_slot", "root_mode", "phase")
_OS_BOOLS = ("pending", "explicit_commit")


def _os(value: Any) -> dict[str, Any] | None:
    """``capabilities.os``: the A/B OS engine of the image (docs/fleet/os-updates.md).

    Known keys are cleaned (a wrong type is dropped); keys a newer agent sends are kept
    as sent, like every other capability (contracts/device-agent-v1.md).
    """
    if not isinstance(value, dict) or not isinstance(value.get("engine"), str) or not value["engine"]:
        return None
    known = {*_OS_STRINGS, *_OS_BOOLS, "data_free_bytes"}
    out: dict[str, Any] = {key: item for key, item in value.items() if key not in known}
    for key in _OS_STRINGS:
        item = value.get(key)
        if isinstance(item, str) and item:
            out[key] = item[:128]
    for key in _OS_BOOLS:
        if isinstance(value.get(key), bool):
            out[key] = value[key]
    free = value.get("data_free_bytes")
    if isinstance(free, int) and not isinstance(free, bool) and free >= 0:
        out["data_free_bytes"] = free
    return out


def _board(value: Any) -> str | None:
    """``capabilities.board``: the board family the agent detected (raspberry-pi, jetson, ...)."""
    if isinstance(value, str) and 0 < len(value) <= _MAX_BOARD:
        return value
    return None


def _unsupported(value: Any) -> dict[str, str] | None:
    """``capabilities.unsupported``: feature -> why the device cannot use it.

    Strings only; at most 32 features, reasons cut to 200 characters. Anything else is dropped.
    """
    if not isinstance(value, dict):
        return None
    out: dict[str, str] = {}
    for feature in sorted(item for item in value if isinstance(item, str)):
        reason = value[feature]
        if not 0 < len(feature) <= _MAX_NAME or not isinstance(reason, str) or not reason.strip():
            continue
        out[feature] = reason.strip()[:_MAX_REASON]
        if len(out) >= _MAX_UNSUPPORTED:
            break
    return out


def unsupported_reason(capabilities: dict[str, Any] | None, feature: str) -> str | None:
    """Why the device said it cannot use ``feature``, or None.

    None also when the agent is older and reports nothing: unknown means allowed, so a
    device that never said what it lacks is never refused for it.
    """
    unsupported = (capabilities or {}).get("unsupported")
    if not isinstance(unsupported, dict):
        return None
    reason = unsupported.get(feature)
    return reason if isinstance(reason, str) and reason else None


def normalize_capabilities(raw: dict[str, Any]) -> dict[str, Any]:
    """Return ``raw`` with the keys the server reads (lists, modules, os, board, unsupported) cleaned.

    A key whose value has the wrong type is removed, so readers can trust the type of
    whatever is stored. Every other key is kept as sent.
    """
    out = dict(raw)
    for key, clean in (
        ("actions", _kinds),
        ("deploy_kinds", _kinds),
        ("deploy_features", _kinds),
        ("modules", _modules),
        ("os", _os),
        ("board", _board),
        ("unsupported", _unsupported),
    ):
        if key not in out:
            continue
        value = clean(out[key])
        if value is None:
            out.pop(key)
        else:
            out[key] = value
    # os_updates: whether the device can take full (A/B) OS updates. A boolean or
    # nothing; an A/B engine report always means true.
    if "os_updates" in out and not isinstance(out["os_updates"], bool):
        out.pop("os_updates")
    if "os" in out:
        out["os_updates"] = True
    return out
