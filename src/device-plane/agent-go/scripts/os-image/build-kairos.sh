#!/usr/bin/env bash
# Build a MeteorCloud OS image on Kairos (optional engine) and push it to the
# organization's MeteorCloud registry. docs/fleet/os-updates.md, "Building images".
#
#   scripts/os-image/build-kairos.sh --base quay.io/kairos/debian:...@sha256:... \
#     --artifact-name meteor-os-2.0 --version 2.0 --board raspberrypi4_64 \
#     --tag registry.example.com/acme/meteor-os:2.0 [--push]
#
# The push makes artifact meteor-os 2.0 (kind docker); add a version of it with kind
# os_update and settings engine kairos, artifact_name meteor-os-2.0, then deploy it. The first install of a device is a
# Kairos install (or a flashable image made with Kairos' AuroraBoot from the same
# image); after that, MeteorCloud updates it with kairos-agent upgrade.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
agent="$(cd "$here/../.." && pwd)"
base="" name="" version="" board="raspberrypi4_64" tag="" push=0 platform="linux/arm64"
while [[ $# -gt 0 ]]; do
  case "$1" in
    --base) base="$2"; shift 2 ;;
    --artifact-name) name="$2"; shift 2 ;;
    --version) version="$2"; shift 2 ;;
    --board) board="$2"; shift 2 ;;
    --tag) tag="$2"; shift 2 ;;
    --platform) platform="$2"; shift 2 ;;
    --push) push=1; shift ;;
    -h|--help) sed -n '2,13p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "unknown option $1" >&2; exit 2 ;;
  esac
done
die() { echo "build-kairos: $*" >&2; exit 1; }
[[ "$base" == *@sha256:* ]] || die "--base must be a Kairos image pinned by digest (name:tag@sha256:...)"
[[ "$name" =~ ^[A-Za-z0-9][A-Za-z0-9._+-]{0,127}$ ]] || die "--artifact-name must match [A-Za-z0-9][A-Za-z0-9._+-]*"
[[ -n "$version" && -n "$tag" ]] || die "--version and --tag are required"
[[ "$version" =~ ^[A-Za-z0-9][A-Za-z0-9._+-]{0,63}$ ]] || die "--version must match [A-Za-z0-9][A-Za-z0-9._+-]*"
bin="bin/meteorcli-linux-${platform#linux/}"
[[ -x "$agent/$bin" ]] || die "build the agent first: $bin (make agent-go-build)"

cd "$agent"
docker buildx build --platform "$platform" \
  --build-arg KAIROS_BASE="$base" --build-arg ARTIFACT_NAME="$name" \
  --build-arg VERSION="$version" --build-arg BOARD="$board" --build-arg METEORCLI_BIN="$bin" \
  -f packaging/os-image/kairos/Dockerfile -t "$tag" $([[ $push -eq 1 ]] && echo --push || echo --load) .
echo "Built $tag (artifact_name $name)."
