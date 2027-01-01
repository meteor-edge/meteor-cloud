"""What a public registry says about an image before it is used: is it there, for which CPUs, and
which ports and data folders it declares. Shown while an app is being made; nothing depends on it.

Contacts registries by the same rules as ``image_digest``: public HTTPS hosts, anonymous only.
"""

from __future__ import annotations

import json
import logging
import re
import urllib.parse
from collections.abc import Iterable
from concurrent.futures import Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from typing import Any, Literal

from app.artifacts import image_digest
from app.artifacts.image_digest import DigestResolutionError, ImageReference, parse_reference

logger = logging.getLogger(__name__)

_PARALLEL = 8
# A manifest list with many platforms, or the config of an image with a long history.
_MAX_BYTES = 1024 * 1024
# Names of the same CPU: devices report the kernel's, images Go's.
_ARCHITECTURES = {
    "x86_64": "amd64",
    "aarch64": "arm64",
    "i386": "386",
    "i686": "386",
    # Docker takes 32-bit ARM without a version as version 7.
    "arm": "arm/v7",
    "armhf": "arm/v7",
}
# For all images of one request; what is not known by then is answered as unknown.
_CHECK_SECONDS = 25.0
_LATE = "The registry took too long to answer."
# Facts by repository and digest, which never change. Docker Hub counts the reads they take as
# pulls of this server's address, but not the question for a tag's digest.
_known: dict[tuple[str, str], ImageFacts] = {}
_KNOWN_MAX = 1000
# What is being read now: a second question about the same build waits for that answer.
_reading: dict[tuple[str, str], Future[ImageFacts]] = {}


@dataclass
class ImageFacts:
    """``missing``: the registry says it is not there. ``unknown``: it could not be asked."""

    status: Literal["ok", "missing", "unknown"]
    message: str | None = None
    # CPU architectures as images name them: amd64, arm64, arm/v7, …
    architectures: list[str] = field(default_factory=list)
    ports: list[str] = field(default_factory=list)
    volumes: list[str] = field(default_factory=list)


def architecture(name: str | None, variant: str | None = None) -> str | None:
    """A CPU name as images write it: aarch64 is arm64, armv7l is arm/v7."""
    value = (name or "").strip().lower()
    if value == "arm" and variant:
        return f"arm/{variant.lower()}"
    if value in _ARCHITECTURES:
        return _ARCHITECTURES[value]
    if match := re.match(r"armv(\d)", value):
        return "arm64" if int(match[1]) >= 8 else f"arm/v{match[1]}"
    return value or None


def runs_on(device: str, architectures: Iterable[str]) -> bool:
    """Whether one of an image's builds runs on this CPU: 32-bit ARM also runs older versions."""
    return any(
        built == device or (built.startswith("arm/v") and device.startswith("arm/v") and built < device)
        for built in architectures
    )


def _for_linux(platform: dict[str, Any]) -> bool:
    return (platform.get("os") or "linux") == "linux"


def platform_architectures(platforms: Iterable[dict[str, Any]]) -> list[str]:
    """The CPUs of a platform list: Linux builds only, without the attestation entries ("unknown")."""
    found = {
        architecture(str(item.get("architecture") or ""), str(item.get("variant") or "") or None)
        for item in platforms
        if _for_linux(item)
    }
    return sorted(name for name in found if name and name != "unknown")


def no_linux_build(name: str, platforms: Iterable[dict[str, Any]]) -> str | None:
    """Why no device can run this, when all its builds are for another system."""
    systems = {item.get("os") for item in platforms} - {None, "", "unknown"}
    return f"{name} has no Linux build, and devices run Linux." if systems and "linux" not in systems else None


class _Registry:
    """Anonymous reads of one repository; the token is asked for once."""

    def __init__(self, reference: ImageReference) -> None:
        self.base = f"https://{reference.registry}/v2/{reference.repository}"
        self.scope = f"repository:{reference.repository}:pull"
        self.token: str | None = None
        # False once a part could not be read.
        self.complete = True

    def digest(self, tag: str) -> str | None:
        """The digest a tag points to now, or None when the registry does not say."""
        status, headers, _ = self._ask("HEAD", f"manifests/{urllib.parse.quote(tag)}")
        digest = (headers.get("docker-content-digest") or "").strip()
        return digest if status == 200 and image_digest.DIGEST_RE.match(digest) else None

    def get(self, path: str) -> tuple[int, bytes]:
        status, headers, body = self._ask("GET", path)
        if status in (301, 302, 307, 308) and headers.get("location"):
            # Blobs are often on another host. It is checked like the first one and gets no token.
            target = urllib.parse.urljoin(f"{self.base}/{path}", headers["location"])
            status, _, body = image_digest._request(target, method="GET", headers={}, limit=_MAX_BYTES)
        return status, body

    def _ask(self, method: str, path: str) -> tuple[int, dict[str, str], bytes]:
        answer = self._send(method, path)
        if answer[0] == 401 and self.token is None:
            self.token = image_digest._bearer_token(answer[1].get("www-authenticate", ""), self.scope)
            answer = self._send(method, path)
        return answer

    def _send(self, method: str, path: str) -> tuple[int, dict[str, str], bytes]:
        headers = {"Accept": image_digest._ACCEPT if path.startswith("manifests/") else "*/*"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        return image_digest._request(f"{self.base}/{path}", method=method, headers=headers, limit=_MAX_BYTES)

    def json(self, path: str) -> dict[str, Any]:
        """The JSON object at ``path``, an empty one when it cannot be read."""
        status, body = self.get(path)
        try:
            data = json.loads(body) if status == 200 else {}
        except ValueError:
            data = None
        if status != 200 or not isinstance(data, dict):
            self.complete = False
            return {}
        return data


def check_image(image: str) -> ImageFacts:
    """What the registry says about ``image``. Never raises for the image or the registry."""
    try:
        reference = parse_reference(image)
    except DigestResolutionError as exc:
        return ImageFacts("missing", str(exc))
    registry = _Registry(reference)
    name = f"{reference.name}:{reference.tag}"
    try:
        digest = reference.digest or registry.digest(reference.tag)
        if digest is None:
            return _read(registry, name, reference.tag)
        key = (registry.base, digest)
        mine: Future[ImageFacts] = Future()
        answer = _reading.setdefault(key, mine)
        if answer is not mine:
            return answer.result(timeout=_CHECK_SECONDS)
        try:
            facts = _known.get(key) or _read(registry, name, digest)
            # Half an answer is asked for again next time.
            if facts.architectures and registry.complete:
                if len(_known) >= _KNOWN_MAX:
                    _known.clear()
                _known[key] = facts
            mine.set_result(facts)
            return facts
        except BaseException as exc:
            mine.set_exception(exc)
            raise
        finally:
            _reading.pop(key, None)
    except TimeoutError:
        return ImageFacts("unknown", _LATE)
    except DigestResolutionError as exc:
        return ImageFacts("unknown", str(exc).replace("; keeping the tag", ""))
    except (ValueError, TypeError, AttributeError, KeyError) as exc:
        logger.info("Unreadable image %s: %s", name, exc)
        return ImageFacts("unknown", f"The registry's answer about {name} could not be read.")


def _read(registry: _Registry, name: str, version: str) -> ImageFacts:
    status, body = registry.get(f"manifests/{urllib.parse.quote(version, safe=":")}")
    # Docker Hub answers 401 for a repository that does not exist.
    if status in (401, 403):
        return ImageFacts("unknown", f"{name} does not exist, or it is private: devices pull without a login.")
    if status == 404:
        return ImageFacts("missing", f"{name} was not found in the registry.")
    if status != 200:
        return ImageFacts("unknown", f"The registry answered HTTP {status} for {name}.")
    return _facts(registry, name, json.loads(body))


def _facts(registry: _Registry, name: str, manifest: dict[str, Any]) -> ImageFacts:
    entries = [item for item in manifest.get("manifests") or [] if item.get("platform")]
    architectures = platform_architectures(item["platform"] for item in entries)
    if entries:
        # Ports and folders are the same for every CPU in practice: read one of them.
        real = [item for item in entries if _for_linux(item["platform"])] or entries
        manifest = registry.json(f"manifests/{real[0]['digest']}")
    config_digest = (manifest.get("config") or {}).get("digest")
    config = registry.json(f"blobs/{config_digest}") if config_digest else {}
    if not entries:
        architectures = platform_architectures([config])
    if problem := no_linux_build(name, [item["platform"] for item in entries] or [config]):
        return ImageFacts("missing", problem)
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
    pool = ThreadPoolExecutor(max_workers=min(_PARALLEL, len(images)))
    lookups = {image: pool.submit(check_image, image) for image in images}
    done, _ = wait(lookups.values(), timeout=_CHECK_SECONDS)
    # Not waited for: a lookup under way ends by itself, each of its requests has a time limit.
    pool.shutdown(wait=False, cancel_futures=True)
    late = ImageFacts("unknown", _LATE)
    return {image: lookup.result() if lookup in done else late for image, lookup in lookups.items()}
