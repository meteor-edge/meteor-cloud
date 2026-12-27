"""What a public registry says about an image before it is used: is it there, for which CPUs, and
which ports and data folders it declares. Shown while an app is being made; nothing depends on it.

Contacts registries by the same rules as ``image_digest``: public HTTPS hosts, anonymous only.
"""

from __future__ import annotations

import json
import logging
import urllib.parse
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Literal

from app.artifacts import image_digest
from app.artifacts.image_digest import DigestResolutionError, ImageReference, parse_reference

logger = logging.getLogger(__name__)

_PARALLEL = 8
# A manifest list with many platforms, or the config of an image with a long history.
_MAX_BYTES = 1024 * 1024
# Names of the same CPU: devices report the kernel's, images Go's.
_ARCHITECTURES = {"x86_64": "amd64", "aarch64": "arm64", "armv8": "arm64", "armhf": "arm", "i386": "386", "i686": "386"}


@dataclass
class ImageFacts:
    """``missing``: the registry says it is not there. ``unknown``: it could not be asked."""

    status: Literal["ok", "missing", "unknown"]
    message: str | None = None
    # CPU architectures as images name them: amd64, arm64, arm, …
    architectures: list[str] = field(default_factory=list)
    ports: list[str] = field(default_factory=list)
    volumes: list[str] = field(default_factory=list)


def architecture(name: str | None) -> str | None:
    """A CPU name as images write it: aarch64 is arm64, armv7l is arm."""
    value = (name or "").strip().lower()
    if value in _ARCHITECTURES:
        return _ARCHITECTURES[value]
    return "arm" if value.startswith("arm") and value != "arm64" else value or None


def platform_architectures(platforms: Iterable[dict[str, Any]]) -> list[str]:
    """The CPUs of a platform list, without the attestation entries ("unknown")."""
    found = {architecture(str(item.get("architecture") or "")) for item in platforms if item.get("os") != "unknown"}
    return sorted(name for name in found if name and name != "unknown")


class _Registry:
    """Anonymous reads of one repository; the token is asked for once."""

    def __init__(self, reference: ImageReference) -> None:
        self.base = f"https://{reference.registry}/v2/{reference.repository}"
        self.scope = f"repository:{reference.repository}:pull"
        self.token: str | None = None

    def get(self, path: str) -> tuple[int, bytes]:
        status, headers, body = self._send(path)
        if status == 401 and self.token is None:
            self.token = image_digest._bearer_token(headers.get("www-authenticate", ""), self.scope)
            status, headers, body = self._send(path)
        if status in (301, 302, 307, 308) and headers.get("location"):
            # Blobs are often on another host. It is checked like the first one and gets no token.
            target = urllib.parse.urljoin(f"{self.base}/{path}", headers["location"])
            status, _, body = image_digest._request(target, method="GET", headers={}, limit=_MAX_BYTES)
        return status, body

    def _send(self, path: str) -> tuple[int, dict[str, str], bytes]:
        headers = {"Accept": image_digest._ACCEPT if path.startswith("manifests/") else "*/*"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        return image_digest._request(f"{self.base}/{path}", method="GET", headers=headers, limit=_MAX_BYTES)

    def json(self, path: str) -> dict[str, Any]:
        """The JSON object at ``path``, an empty one when it cannot be read."""
        status, body = self.get(path)
        try:
            data = json.loads(body) if status == 200 else {}
        except ValueError:
            data = {}
        return data if isinstance(data, dict) else {}


def check_image(image: str) -> ImageFacts:
    """What the registry says about ``image``. Never raises for the image or the registry."""
    try:
        reference = parse_reference(image)
    except DigestResolutionError as exc:
        return ImageFacts("missing", str(exc))
    registry = _Registry(reference)
    name = f"{reference.name}:{reference.tag}"
    try:
        status, body = registry.get(f"manifests/{urllib.parse.quote(reference.digest or reference.tag)}")
        # Docker Hub answers 401 for a repository that does not exist.
        if status in (401, 403):
            return ImageFacts("unknown", f"{name} does not exist, or it is private: devices pull without a login.")
        if status == 404:
            return ImageFacts("missing", f"{name} was not found in the registry.")
        if status != 200:
            return ImageFacts("unknown", f"The registry answered HTTP {status} for {name}.")
        manifest = json.loads(body)
        return _facts(registry, manifest)
    except DigestResolutionError as exc:
        return ImageFacts("unknown", str(exc).replace("; keeping the tag", ""))
    except (ValueError, TypeError, AttributeError, KeyError) as exc:
        logger.info("Unreadable image %s: %s", name, exc)
        return ImageFacts("unknown", f"The registry's answer about {name} could not be read.")


def _facts(registry: _Registry, manifest: dict[str, Any]) -> ImageFacts:
    entries = [item for item in manifest.get("manifests") or [] if item.get("platform")]
    architectures = platform_architectures(item["platform"] for item in entries)
    if entries:
        # Ports and folders are the same for every CPU in practice: read one of them.
        real = [item for item in entries if item["platform"].get("os") != "unknown"] or entries
        manifest = registry.json(f"manifests/{real[0]['digest']}")
    config_digest = (manifest.get("config") or {}).get("digest")
    config = registry.json(f"blobs/{config_digest}") if config_digest else {}
    if not entries:
        architectures = platform_architectures([config])
    settings = config.get("config") or {}
    return ImageFacts(
        "ok",
        architectures=architectures,
        ports=sorted(settings.get("ExposedPorts") or {}, key=lambda port: (len(port), port)),
        volumes=sorted(path.rstrip("/") for path in settings.get("Volumes") or {} if path.startswith("/")),
    )


def check_images(images: list[str]) -> dict[str, ImageFacts]:
    """``check_image`` for each, several at a time."""
    if not images:
        return {}
    with ThreadPoolExecutor(max_workers=min(_PARALLEL, len(images))) as pool:
        return dict(zip(images, pool.map(check_image, images), strict=True))
