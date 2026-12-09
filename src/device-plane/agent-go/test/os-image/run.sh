#!/usr/bin/env bash
# Tests for the A/B image files that run on the device: meteorcli-ab-persist
# (packaging/os-image/common) and the unit files. No root, no systemd needed.
set -euo pipefail
# The device runs these with GNU coreutils (chmod/chown --reference, stat -c):
# say so instead of failing halfway on BSD tools (macOS).
probe="$(mktemp)"
gnu=1
chmod --reference="$probe" "$probe" 2>/dev/null && stat -c %a "$probe" >/dev/null 2>&1 || gnu=0
rm -f "$probe"
if [ "$gnu" = 0 ]; then
  echo "skip: test/os-image/run.sh needs GNU coreutils (Linux, or gchmod/gstat first in PATH)"
  exit 0
fi
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
pkg="$here/../../packaging/os-image"
fails=0
check() { if eval "$2"; then echo "ok   $1"; else echo "FAIL $1"; fails=$((fails + 1)); fi; }

root="$(mktemp -d)"
trap 'rm -rf "$root"' EXIT
mkdir -p "$root/usr/local/bin" "$root/etc/meteorcli" "$root/var/lib/meteorcli" "$root/usr/lib/meteorcli" "$root/data"
printf 'seed-v1' >"$root/usr/lib/meteorcli/meteorcli"
chmod 0755 "$root/usr/lib/meteorcli/meteorcli"
printf 'from-image' >"$root/etc/meteorcli/config.json"
cp "$pkg/common/persistent-paths" "$root/usr/lib/meteorcli/persistent-paths"
mkdir -p "$root/etc/NetworkManager/system-connections" "$root/var/lib/meteorcli/identity"
chmod 0700 "$root/var/lib/meteorcli/identity"
printf 'wifi' >"$root/etc/NetworkManager/system-connections/home.nmconnection"

METEOR_ROOT="$root" sh "$pkg/common/meteorcli-ab-persist"
check "first boot copies the image's config" '[[ $(cat "$root/data/meteorcli/etc/config.json") == from-image ]]'
check "first boot copies the Wi-Fi profiles" '[[ $(cat "$root/data/meteorcli/nm-connections/home.nmconnection") == wifi ]]'
check "first boot keeps modes" '[[ $(stat -c %a "$root/data/meteorcli/var-lib/identity") == 700 ]]'
check "paths missing from the image become empty directories" '[[ -d "$root/data/meteorcli/docker" ]]'
check "first boot seeds the binary" '[[ $(cat "$root/data/meteorcli/usr-local/bin/meteorcli") == seed-v1 && -x "$root/data/meteorcli/usr-local/bin/meteorcli" ]]'

# The agent updated itself and its state changed; then a new OS (new seed, new image config) boots.
printf 'agent-v2' >"$root/data/meteorcli/usr-local/bin/meteorcli"
printf 'device-state' >"$root/data/meteorcli/var-lib/state.json"
printf 'seed-v3' >"$root/usr/lib/meteorcli/meteorcli"
printf 'new-image' >"$root/etc/meteorcli/config.json"
METEOR_ROOT="$root" sh "$pkg/common/meteorcli-ab-persist"
check "an OS update keeps the updated agent" '[[ $(cat "$root/data/meteorcli/usr-local/bin/meteorcli") == agent-v2 ]]'
check "an OS update keeps the config" '[[ $(cat "$root/data/meteorcli/etc/config.json") == from-image ]]'
check "an OS update keeps the state" '[[ $(cat "$root/data/meteorcli/var-lib/state.json") == device-state ]]'

rm "$root/data/meteorcli/usr-local/bin/meteorcli"
METEOR_ROOT="$root" sh "$pkg/common/meteorcli-ab-persist"
check "a lost binary is seeded again" '[[ $(cat "$root/data/meteorcli/usr-local/bin/meteorcli") == seed-v3 ]]'

units=0
while read -r path dir _; do
  [[ -n "$path" && "$path" != \#* ]] || continue
  units=$((units + 1))
  # systemd requires the unit name to be the escaped mount path (systemd-escape --path).
  name="$(printf '%s' "${path#/}" | sed -e 's/-/\\x2d/g' -e 's|/|-|g').mount"
  unit="$pkg/common/systemd/$name"
  check "$name exists for $path" '[[ -f "$unit" ]]'
  check "$name binds /data/meteorcli/$dir" 'grep -qx "What=/data/meteorcli/$dir" "$unit" && grep -qx "Where=$path" "$unit"'
done <"$pkg/common/persistent-paths"
check "one mount unit per persistent path" '[[ $(ls "$pkg"/common/systemd/*.mount | wc -l) -eq $units ]]'
check "the guard only runs on A/B images" 'grep -q "^ConditionPathExists=|/usr/lib/meteorcli/os-image.json" "$here/../../packaging/meteorcli-os-guard.service" && grep -q "^ConditionPathExists=|/etc/kairos-release" "$here/../../packaging/meteorcli-os-guard.service"'
check "os-image.json template is valid JSON" 'sed "s/@[A-Z_]*@/x/g" "$pkg/common/os-image.json.in" | python3 -m json.tool >/dev/null'

# A missing path list fails loudly (it would otherwise mount empty directories).
empty="$(mktemp -d)"
check "a missing persistent-paths list fails" '! METEOR_ROOT="$empty" sh "$pkg/common/meteorcli-ab-persist" 2>/dev/null'
check "nothing is seeded without the list" '[[ ! -d "$empty/data/meteorcli/etc" ]]'
rm -rf "$empty"

# A failure in the loop is not hidden: an unreadable source stops the script.
broken="$(mktemp -d)"
mkdir -p "$broken/usr/lib/meteorcli" "$broken/etc/meteorcli" "$broken/var/lib/meteorcli" "$broken/data/meteorcli"
printf '/etc/meteorcli etc\n/var/lib/meteorcli var-lib\n' >"$broken/usr/lib/meteorcli/persistent-paths"
printf 'x' >"$broken/data/meteorcli/etc" # a file where the first directory must go
check "a seeding error fails the script" '! METEOR_ROOT="$broken" sh "$pkg/common/meteorcli-ab-persist" 2>/dev/null'
check "it stops at the error, before seeding later paths" '[[ ! -e "$broken/data/meteorcli/var-lib/.meteor-seeded" ]]'
rm -rf "$broken"

# Docker, containerd and the agent require their mounts (drop-ins the image build writes).
dropins="$(mktemp -d)"
bash "$pkg/common/make-units.sh" --dropins "$dropins"
for svc in docker.service containerd.service meteorcli.service meteorcli-helper.socket; do
  check "$svc requires its persistent mounts" 'grep -q "^RequiresMountsFor=" "$dropins/$svc.d/meteor-persist.conf"'
done
check "docker requires /var/lib/docker" 'grep -qx "RequiresMountsFor=/var/lib/docker" "$dropins/docker.service.d/meteor-persist.conf"'
check "the agent requires its state, config and binary" '[[ $(grep -c "^RequiresMountsFor=" "$dropins/meteorcli.service.d/meteor-persist.conf") -eq 3 ]]'
check "NetworkManager only waits (a device stays reachable)" '[[ ! -d "$dropins/NetworkManager.service.d" ]]'
check "the image build installs the drop-ins" 'grep -q "make-units.sh\" --dropins" "$here/../../scripts/os-image/build-mender-ab.sh"'
rm -rf "$dropins"

# The rendered image file is valid JSON for an accepted version; the build
# scripts refuse versions that would break it.
render() { sed -e "s|@ENGINE@|mender|" -e "s|@ARTIFACT_NAME@|os-1|" -e "s|@VERSION@|$1|" -e "s|@BOARD@|raspberrypi4_64|" "$pkg/common/os-image.json.in"; }
check "a rendered os-image.json is valid JSON" 'render "2026.12.0+rc1" | python3 -c "import json,sys; assert json.load(sys.stdin)[\"version\"] == \"2026.12.0+rc1\""'
mender_build="$here/../../scripts/os-image/build-mender-ab.sh"
kairos_build="$here/../../scripts/os-image/build-kairos.sh"
fake_convert="$(mktemp -d)"
printf '#!/bin/sh\nexit 0\n' >"$fake_convert/docker-mender-convert"; chmod +x "$fake_convert/docker-mender-convert"
touch "$fake_convert/golden.img"
mender_cfg() { bash "$mender_build" --image "$fake_convert/golden.img" --artifact-name a --version 1.0 --mender-convert "$fake_convert" "$@" 2>&1 || true; }
check "build-mender-ab.sh maps the default board to its config" 'mender_cfg | grep -q "raspberrypi4_bookworm_64bit_config"'
check "build-mender-ab.sh maps --board raspberrypi5_64 --os trixie" 'mender_cfg --board raspberrypi5_64 --os trixie | grep -q "raspberrypi5_trixie_64bit_config"'
check "the Kairos Dockerfile refuses multi-line build arguments" 'grep -q "wc -l" "$pkg/kairos/Dockerfile"'
rm -rf "$fake_convert"
check "build-mender-ab.sh refuses a version with quotes" 'grep -q "\-\-version must match" "$mender_build"'
check "build-kairos.sh refuses a version with quotes" 'grep -q "\-\-version must match" "$kairos_build"'
check "the Kairos Dockerfile checks the version" 'grep -q "VERSION" "$pkg/kairos/Dockerfile" && grep -q "grep -Eq" "$pkg/kairos/Dockerfile"'
check "Kairos merges the bind mounts (custom-layout.env)" 'grep -q "environment_file: /run/cos/custom-layout.env" "$pkg/kairos/oem/90_meteor.yaml"'

[[ $fails -eq 0 ]] || { echo "$fails failed"; exit 1; }
echo "all passed"
