#!/usr/bin/env bash
# Tests for the A/B image files that run on the device: meteorcli-ab-persist
# (packaging/os-image/common) and the unit files. No root, no systemd needed.
set -euo pipefail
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
check "the guard only runs on A/B images" 'grep -q "^ConditionPathExists=/usr/lib/meteorcli/os-image.json" "$here/../../packaging/meteorcli-os-guard.service"'
check "os-image.json template is valid JSON" 'sed "s/@[A-Z_]*@/x/g" "$pkg/common/os-image.json.in" | python3 -m json.tool >/dev/null'

[[ $fails -eq 0 ]] || { echo "$fails failed"; exit 1; }
echo "all passed"
