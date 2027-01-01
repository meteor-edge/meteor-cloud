"""The newest published meteorcli version, read from the release manifest devices update from."""

from __future__ import annotations

import json
import logging
import re
import threading
import time
import urllib.request

from app.core.config import Settings

logger = logging.getLogger(__name__)

MANIFEST_NAME = "meteorcli-release.json"  # as in src/device-plane/agent-go/internal/update
TIMEOUT_SECONDS = 3.0
# A release is at most a few a day: look again every 10 minutes, or after 5 when it failed.
FRESH_SECONDS = 600.0
RETRY_SECONDS = 300.0
_VERSION = re.compile(r"^\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?$")

_lock = threading.Lock()
_cache: dict[str, tuple[float, str | None]] = {}


def _fetch(url: str) -> str | None:
    # Only to show it: the device checks the signed manifest itself before it installs anything.
    with urllib.request.urlopen(f"{url.rstrip('/')}/{MANIFEST_NAME}", timeout=TIMEOUT_SECONDS) as response:
        data = json.loads(response.read(64_000))
    version = data.get("version") if isinstance(data, dict) else None
    return version if isinstance(version, str) and _VERSION.match(version) else None


def latest_agent_version(settings: Settings) -> str | None:
    """The latest release's version, or None when it is not known (no AGENT_RELEASE_URL, offline)."""
    url = settings.agent_release_url.strip()
    if not url:
        return None
    now = time.monotonic()
    with _lock:
        cached = _cache.get(url)
        if cached and cached[0] > now:
            return cached[1]
    try:
        version = _fetch(url)
        expires = now + FRESH_SECONDS
    except Exception as exc:  # noqa: BLE001 - any failure only means "not known"
        logger.info("latest meteorcli release not readable from %s: %s", url, exc)
        version, expires = None, now + RETRY_SECONDS
    with _lock:
        _cache[url] = (expires, version)
    return version


def clear_cache() -> None:
    with _lock:
        _cache.clear()
