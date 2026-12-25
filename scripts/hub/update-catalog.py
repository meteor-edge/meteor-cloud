#!/usr/bin/env python3
"""Find newer upstream releases for the MeteorHub catalog and pin them (stdlib only).

For every app with an ``upstream`` block in src/control-plane/app/hub/catalog/*/app.toml:

- list the repository's tags and keep those matching ``tag_pattern``;
- take the newest one that ``track`` allows ("patch": same major.minor, "minor": same
  major, "major": any) and that is newer than the pinned tag;
- check that its index has every architecture the app lists (as check-images.py does);
- with ``--write``, pin it: the image tag and digest in app.toml (or, for an image built
  with MeteorCloud, the ``FROM`` or ``ARG UPSTREAM=`` line of its Dockerfile under src/device-plane/hub-images/),
  and ``version = "<new>-1"``.

A newer major version that ``track`` does not allow is only reported.

Usage: python scripts/hub/update-catalog.py [--write] [--tag <tag>] [--summary out.json] [app ...]
``--tag`` pins exactly that release of one app: the one an earlier run found.
The summary is a JSON list of {"slug", "title", "old", "new", "major", "notes", "platform_image",
"variants_by_hand", "files"}.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import re
import sys
import tomllib
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MAX_TAG_PAGES = 50
CATALOG = ROOT / "src" / "control-plane" / "app" / "hub" / "catalog"
HUB_IMAGES = ROOT / "src" / "device-plane" / "hub-images"

_spec = importlib.util.spec_from_file_location("check_images", Path(__file__).with_name("check-images.py"))
assert _spec and _spec.loader
images = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(images)


def numbers(tag: str) -> tuple[int, ...]:
    """The version numbers of a tag: "2.1.4-alpine" -> (2, 1, 4)."""
    return tuple(int(part) for part in re.findall(r"\d+", tag))


def allowed(current: str, candidate: str, track: str) -> bool:
    old, new = numbers(current), numbers(candidate)
    if new <= old:
        return False
    if track == "patch":
        return new[:2] == old[:2]
    if track == "minor":
        return new[:1] == old[:1]
    return True


def newest(current: str, tags: list[str], pattern: str, track: str) -> tuple[str | None, str | None]:
    """(newest tag that track allows, newest tag of any version) newer than ``current``."""
    matching = [tag for tag in tags if re.fullmatch(pattern, tag) and numbers(tag) > numbers(current)]
    in_track = [tag for tag in matching if allowed(current, tag, track)]
    pick = max(in_track, key=numbers) if in_track else None
    latest = max(matching, key=numbers) if matching else None
    return pick, latest


def _get_json(url: str, repository: str) -> tuple[dict, dict[str, str]]:
    status, headers, body = images._get(url, None)
    if status == 401:
        challenge = next((v for k, v in headers.items() if k.lower() == "www-authenticate"), "")
        status, headers, body = images._get(url, images._token(challenge, repository))
    if status != 200:
        raise LookupError(f"{url}: registry answered {status}")
    return json.loads(body), headers


def list_tags(image: str) -> list[str]:
    host, repository, _ = images.split(image)
    url = f"https://{host}/v2/{repository}/tags/list?n=1000"
    tags: list[str] = []
    for _ in range(MAX_TAG_PAGES):
        body, headers = _get_json(url, repository)
        tags.extend(body.get("tags") or [])
        link = next((v for k, v in headers.items() if k.lower() == "link"), "")
        found = re.match(r"<([^>]+)>", link)
        if not found:
            return tags
        url = urllib.parse.urljoin(f"https://{host}", found.group(1))
    raise LookupError(f"{image}: more than {MAX_TAG_PAGES} pages of tags; the list is not complete")


def index_digest(image: str, tag: str) -> tuple[str, dict]:
    """The digest of the tag's manifest (the sha256 of its exact bytes) and the manifest."""
    host, repository, _ = images.split(image)
    url = f"https://{host}/v2/{repository}/manifests/{tag}"
    status, headers, body = images._get(url, None)
    if status == 401:
        challenge = next((v for k, v in headers.items() if k.lower() == "www-authenticate"), "")
        status, headers, body = images._get(url, images._token(challenge, repository))
    if status != 200:
        raise LookupError(f"{image.rsplit(':', 1)[0]}:{tag}: registry answered {status}")
    return f"sha256:{hashlib.sha256(body).hexdigest()}", json.loads(body)


def image_names(upstream: dict) -> set[str]:
    """How an image of ``upstream`` may be written: "ghcr.io/org/app", or for Docker Hub also "org/app"."""
    registry, repository = upstream["registry"].removesuffix("/"), upstream["repository"]
    if registry in ("docker.io", "registry-1.docker.io", "index.docker.io"):
        bare = repository.removeprefix("library/")
        return {bare, f"library/{bare}", f"docker.io/{bare}", f"docker.io/library/{bare}"}
    return {f"{registry}/{repository}"}


def pinned(app_dir: Path, app: dict) -> tuple[str, str, Path, str | None] | None:
    """(image without tag, pinned tag, file that pins it, catalog service or None) of the upstream image."""
    names = image_names(app["upstream"])
    for service in app["stack"]["services"]:
        if service.get("platform_image"):
            continue
        name, _, tag = service["image"].rpartition(":")
        if name in names:
            return name, tag, app_dir / "app.toml", service["name"]
    # Built with MeteorCloud on top of the upstream image: its Dockerfile pins it.
    for dockerfile in sorted(HUB_IMAGES.glob("*/Dockerfile")):
        found = re.search(r"^(?:FROM\s+|ARG UPSTREAM=)(\S+):([^@\s]+)@sha256:[0-9a-f]{64}", dockerfile.read_text(), re.MULTILINE)
        if found and found.group(1) in names:
            return found.group(1), found.group(2), dockerfile, None
    return None


def variants_of(app: dict, service: str | None) -> list[dict]:
    """The variants that swap the image of ``service``."""
    return [v for v in app.get("variants", []) if service and (v.get("image") or {}).get("service") == service]


def pin(
    app_dir: Path, app: dict, name: str, old: str, new: str, digest: str, where: Path, service: str | None
) -> list[Path]:
    """Write the new tag and digest (also of variants on the same tag), and the app's new version.

    Nothing is written unless all of it can be: app.toml is read back before that.
    """
    text = where.read_text()
    if where.name == "Dockerfile":
        text, count = re.subn(
            rf"^((?:FROM\s+|ARG UPSTREAM=){re.escape(name)}):{re.escape(old)}@sha256:[0-9a-f]{{64}}",
            rf"\g<1>:{new}@{digest}",
            text,
            count=1,
            flags=re.MULTILINE,
        )
    else:
        text, count = re.subn(
            rf'(image = "{re.escape(name)}):{re.escape(old)}"(\s*\n\s*image_digest = )"sha256:[0-9a-f]{{64}}"',
            rf'\g<1>:{new}"\g<2>"{digest}"',
            text,
        )
    if count == 0:
        raise ValueError(f"{app['slug']}: could not find {name}:{old} with its digest in {where.name}")
    if service is not None:
        # A variant on the same tag runs the same image: it moves with it.
        text = re.sub(
            rf'(service = "{re.escape(service)}", tag = ){re.escape(json.dumps(old))}(, digest = )"sha256:[0-9a-f]{{64}}"',
            rf'\g<1>"{new}"\g<2>"{digest}"',
            text,
        )
    manifest = app_dir / "app.toml"
    version = ".".join(str(part) for part in numbers(new)) + "-1"
    toml = text if where == manifest else manifest.read_text()
    toml = re.sub(r'^(\s*version\s*=\s*)"[^"]+"', rf'\g<1>"{version}"', toml, count=1, flags=re.MULTILINE)
    written = tomllib.loads(toml)
    if written["version"] != version:
        raise ValueError(f"{app['slug']}: could not find the version line in app.toml")
    left = [v["key"] for v in variants_of(written, service) if v["image"]["tag"] == old]
    if left:
        raise ValueError(f"{app['slug']}: could not find the tag {old} of variant {', '.join(left)} in app.toml")
    where.write_text(text)
    manifest.write_text(toml)
    return sorted({where, manifest})


def update(app_dir: Path, *, write: bool, tag: str | None = None) -> tuple[dict | None, list[str]]:
    """The update found for one app (or None) and the problems on the way."""
    app = tomllib.loads((app_dir / "app.toml").read_text())
    upstream = app.get("upstream")
    if not upstream:
        return None, []
    found = pinned(app_dir, app)
    if found is None:
        return None, [f"{app['slug']}: no pinned image of {upstream['repository']}"]
    name, old, where, service = found
    try:
        tags = [tag] if tag else list_tags(f"{name}:{old}")
        pick, latest = newest(old, tags, upstream["tag_pattern"], upstream.get("track", "minor"))
    except (LookupError, OSError, ValueError) as error:
        return None, [f"{app['slug']}: {error}"]
    if latest and latest != pick:
        print(f"note: {app['slug']}: {latest} is out of track {upstream.get('track', 'minor')!r}; update it by hand")
    if pick is None:
        return None, [f"{app['slug']}: {tag} is not an update of {old} that the app allows"] if tag else []
    try:
        digest, index = index_digest(f"{name}:{pick}", pick)
    except (LookupError, OSError, ValueError) as error:
        return None, [f"{app['slug']}: {error}"]
    wanted = set(app["architectures"])
    missing = wanted - images.architectures(index)
    if missing:
        return None, [f"{app['slug']}: {name}:{pick} has no {', '.join(sorted(missing))}; not updated"]
    # Variants with their own tag (another build of the image) are left for a person.
    by_hand = [v["key"] for v in variants_of(app, service) if v["image"]["tag"] != old]
    for key in by_hand:
        print(f"note: {app['slug']}: variant {key} pins its own tag; update it by hand")
    try:
        files = pin(app_dir, app, name, old, pick, digest, where, service) if write else []
    except ValueError as error:
        return None, [str(error)]
    return {
        "slug": app["slug"],
        "title": app["title"],
        "old": old,
        "new": pick,
        "major": numbers(pick)[:1] != numbers(old)[:1],
        "notes": upstream.get("notes", ""),
        "platform_image": service is None,
        "variants_by_hand": by_hand,
        "files": [str(path.relative_to(ROOT)) for path in files],
    }, []


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--write", action="store_true", help="pin the new versions")
    parser.add_argument("--tag", help="the release to pin, for one app")
    parser.add_argument("--summary", type=Path, help="write the updates found as JSON")
    parser.add_argument("apps", nargs="*")
    args = parser.parse_args(argv)
    if args.tag and len(args.apps) != 1:
        parser.error("--tag needs exactly one app")
    folders = (
        [CATALOG / name for name in args.apps] if args.apps else sorted(p for p in CATALOG.iterdir() if p.is_dir())
    )
    found, problems = [], []
    for folder in folders:
        item, issues = update(folder, write=args.write, tag=args.tag)
        problems += issues
        if item:
            found.append(item)
            print(f"update: {item['slug']} {item['old']} -> {item['new']}")
    for problem in problems:
        print(f"problem: {problem}")
    if args.summary:
        args.summary.write_text(json.dumps(found, indent=2) + "\n")
    print(f"checked {len(folders)} apps, {len(found)} updates, {len(problems)} problems")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
