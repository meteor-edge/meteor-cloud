#!/usr/bin/env python3
"""Check the images of the MeteorHub catalog against their registries (stdlib only).

For every pinned image (and variant) of src/control-plane/app/hub/catalog/*/app.toml:
the digest exists, it is a multi-arch index, and it has every architecture the app lists
(arm/v6 counts for armv7). Platform images (built with MeteorCloud) are skipped.

Usage: python scripts/hub/check-images.py [app ...]   (exit 1 on any problem)
"""

from __future__ import annotations

import json
import sys
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

CATALOG = Path(__file__).resolve().parents[2] / "src" / "control-plane" / "app" / "hub" / "catalog"
INDEX_TYPES = (
    "application/vnd.oci.image.index.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
)
ACCEPT = ", ".join(
    (*INDEX_TYPES, "application/vnd.oci.image.manifest.v1+json", "application/vnd.docker.distribution.manifest.v2+json")
)


def split(image: str) -> tuple[str, str, str]:
    """(registry host, repository, tag) of "repo:tag", "host/repo:tag"."""
    name, _, tag = image.rpartition(":") if ":" in image.split("/")[-1] else (image, "", "latest")
    first = name.split("/", 1)[0]
    if "." in first or ":" in first or first == "localhost":
        host, repository = name.split("/", 1)
    else:
        host, repository = "registry-1.docker.io", name if "/" in name else f"library/{name}"
    if host == "docker.io":
        host = "registry-1.docker.io"
    return host, repository, tag


def _get(url: str, token: str | None) -> tuple[int, dict[str, str], bytes]:
    request = urllib.request.Request(url, headers={"Accept": ACCEPT, "User-Agent": "meteorhub-check-images"})
    if token:
        request.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, dict(response.headers), response.read()
    except urllib.error.HTTPError as error:
        return error.code, dict(error.headers), error.read()


def _token(challenge: str, repository: str) -> str:
    params = dict(
        part.split("=", 1) for part in challenge.removeprefix("Bearer ").replace('"', "").split(",") if "=" in part
    )
    query = {"service": params.get("service", ""), "scope": params.get("scope", f"repository:{repository}:pull")}
    with urllib.request.urlopen(f"{params['realm']}?{urllib.parse.urlencode(query)}", timeout=30) as response:
        body = json.load(response)
    return body.get("token") or body.get("access_token", "")


def manifest(image: str, reference: str) -> dict:
    host, repository, _ = split(image)
    url = f"https://{host}/v2/{repository}/manifests/{reference}"
    status, headers, body = _get(url, None)
    if status == 401:
        challenge = next((v for k, v in headers.items() if k.lower() == "www-authenticate"), "")
        status, headers, body = _get(url, _token(challenge, repository))
    if status != 200:
        raise LookupError(f"{image}@{reference}: registry answered {status}")
    return json.loads(body)


def architectures(index: dict) -> set[str]:
    found = set()
    for entry in index.get("manifests", []):
        platform = entry.get("platform") or {}
        if platform.get("os") != "linux":
            continue
        arch, variant = platform.get("architecture"), platform.get("variant")
        if arch == "arm" and variant in ("v7", "v6"):
            found.add("armv7")
        elif arch in ("amd64", "arm64"):
            found.add(arch)
    return found


def check(app_dir: Path) -> list[str]:
    app = tomllib.loads((app_dir / "app.toml").read_text())
    wanted = set(app["architectures"])
    images = []
    for service in app["stack"]["services"]:
        if not service.get("platform_image"):
            images.append((service["image"], service["image_digest"]))
    for variant in app.get("variants", []):
        image = variant.get("image")
        if image:
            base = next(s["image"] for s in app["stack"]["services"] if s["name"] == image["service"])
            images.append((f"{base.rsplit(':', 1)[0]}:{image['tag']}", image["digest"]))
    problems = []
    for image, digest in images:
        try:
            index = manifest(image, digest)
            if index.get("mediaType") not in INDEX_TYPES and "manifests" not in index:
                problems.append(f"{app['slug']}: {image}@{digest} is a single-arch image, not an index")
                continue
            missing = wanted - architectures(index)
            if missing:
                problems.append(f"{app['slug']}: {image}@{digest} has no {', '.join(sorted(missing))}")
        except (LookupError, OSError, ValueError) as error:
            problems.append(f"{app['slug']}: {error}")
            continue
        # Only a note: the digest is what devices pull, whatever becomes of the tag.
        try:
            tag = manifest(image, split(image)[2])
            if json.dumps(tag, sort_keys=True) != json.dumps(index, sort_keys=True):
                print(f"note: {app['slug']}: tag {image} has moved past the pinned digest (an update is available)")
        except (LookupError, OSError, ValueError) as error:
            print(f"note: {app['slug']}: the tag could not be checked: {error}")
    return problems


def main(names: list[str]) -> int:
    folders = [CATALOG / name for name in names] if names else sorted(p for p in CATALOG.iterdir() if p.is_dir())
    problems = [problem for folder in folders for problem in check(folder)]
    for problem in problems:
        print(f"problem: {problem}")
    print(f"checked {len(folders)} apps, {len(problems)} problems")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
