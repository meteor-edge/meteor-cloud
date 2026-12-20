#!/usr/bin/env python3
"""Check that every place that names an SDK's version names the same one.

    python scripts/sdk_versions.py                      # check all SDKs, print versions
    python scripts/sdk_versions.py --tag sdk/go/v0.1.0  # also check a release tag

A release tag is ``sdk/<sdk>/v<version>`` (``go``, ``typescript``, ``cpp``); Go
needs exactly this form for a module in a subfolder. A suffix (``-rc.1``) marks a
pre-release; C++ has none, because CMake versions are numbers only. With ``--tag`` the script
prints ``sdk=<sdk>`` and ``version=<version>`` lines (for ``$GITHUB_OUTPUT``) and
fails unless the files in the checkout carry that version. Exit code 1 on any
mismatch.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

SEMVER = re.compile(r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?$")
TAG = re.compile(r"^sdk/(go|typescript|cpp)/v(.+)$")
RELEASED = ("go", "typescript", "cpp")


def _regex(path: str, pattern: str):
    rx = re.compile(pattern, re.MULTILINE)

    def read(root: Path) -> str | None:
        m = rx.search((root / path).read_text(encoding="utf-8"))
        return m.group(1) if m else None

    return path, read


def _json(path: str, *keys: str):
    def read(root: Path) -> str | None:
        value = json.loads((root / path).read_text(encoding="utf-8"))
        for key in keys:
            if not isinstance(value, dict) or key not in value:
                return None
            value = value[key]
        return value if isinstance(value, str) else None

    return f"{path} ({'.'.join(keys)})", read


# Every place that names a version, per SDK. The first one is the source of truth.
SOURCES = {
    "go": [_regex("sdk/go/transport.go", r'^const Version = "([^"]+)"')],
    "typescript": [
        _json("sdk/typescript/package.json", "version"),
        _json("sdk/typescript/package-lock.json", "version"),
        _json("sdk/typescript/package-lock.json", "packages", "", "version"),
        _regex("sdk/typescript/src/transport.ts", r'^export const VERSION = "([^"]+)"'),
    ],
    "cpp": [
        _regex("sdk/cpp/CMakeLists.txt", r"^project\(meteorcloud VERSION ([0-9.]+)"),
        _regex("sdk/cpp/src/transport.cpp", r'^#define METEORCLOUD_VERSION "([^"]+)"'),
    ],
    "python": [
        _regex("sdk/python/pyproject.toml", r'^version = "([^"]+)"'),
        _regex("sdk/python/src/meteorcloud/__init__.py", r'^__version__ = "([^"]+)"'),
        _regex("sdk/python/src/meteorcloud/_http.py", r'^USER_AGENT = "meteorcloud-python/([^"]+)"'),
    ],
}


def versions(root: Path, sdk: str) -> list[tuple[str, str | None]]:
    """(place, version or None) for every place that names the SDK's version."""
    out = []
    for name, read in SOURCES[sdk]:
        try:
            out.append((name, read(root)))
        except (OSError, ValueError):
            out.append((name, None))
    return out


def check_tree(root: Path) -> tuple[dict[str, str], list[str]]:
    """The version of each SDK and a list of problems (empty when all agree)."""
    found: dict[str, str] = {}
    problems: list[str] = []
    for sdk in SOURCES:
        places = versions(root, sdk)
        first = places[0][1]
        for name, version in places:
            if version is None:
                problems.append(f"{sdk}: no version found in {name}")
            elif not SEMVER.match(version):
                problems.append(f"{sdk}: {name} has {version!r}, not MAJOR.MINOR.PATCH")
            elif version != first:
                problems.append(f"{sdk}: {name} has {version}, {places[0][0]} has {first}")
        if first is not None:
            found[sdk] = first
    return found, problems


def parse_tag(tag: str) -> tuple[str, str]:
    """``sdk/go/v0.1.0`` -> ``("go", "0.1.0")``. ValueError for anything else."""
    tag = tag.removeprefix("refs/tags/")
    m = TAG.match(tag)
    if not m or not SEMVER.match(m.group(2)):
        raise ValueError(f"{tag!r} is not a release tag sdk/<{'|'.join(RELEASED)}>/v<MAJOR.MINOR.PATCH>")
    return m.group(1), m.group(2)


GO_MODULE = re.compile(r"^module (\S+)$", re.MULTILINE)


def check_tag(root: Path, tag: str) -> tuple[str, str, list[str]]:
    sdk, version = parse_tag(tag)
    found, problems = check_tree(root)
    problems = [p for p in problems if p.startswith(f"{sdk}:")]
    if sdk == "cpp" and "-" in version:
        problems.append(f"cpp: {version} has a suffix; CMake versions are MAJOR.MINOR.PATCH only")
    if sdk == "go":
        major = int(version.split(".")[0])
        m = GO_MODULE.search((root / "sdk/go/go.mod").read_text(encoding="utf-8"))
        module = m.group(1) if m else ""
        if major >= 2 and not module.endswith(f"/v{major}"):
            problems.append(f"go: version {version} needs the module path to end in /v{major} (sdk/go/go.mod has {module!r})")
    if not problems and found.get(sdk) != version:
        problems.append(f"{sdk}: tag {tag} is version {version}, the files say {found.get(sdk)}")
    return sdk, version, problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--tag", help="release tag to check, e.g. sdk/go/v0.1.0")
    args = parser.parse_args(argv)

    if args.tag:
        try:
            sdk, version, problems = check_tag(args.root, args.tag)
        except ValueError as e:
            print(f"error: {e}", file=sys.stderr)
            return 1
        for p in problems:
            print(f"error: {p}", file=sys.stderr)
        if problems:
            return 1
        print(f"sdk={sdk}")
        print(f"version={version}")
        return 0

    found, problems = check_tree(args.root)
    for p in problems:
        print(f"error: {p}", file=sys.stderr)
    for sdk, version in found.items():
        print(f"{sdk} {version}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
