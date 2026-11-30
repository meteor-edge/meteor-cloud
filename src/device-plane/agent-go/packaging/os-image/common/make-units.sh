#!/usr/bin/env bash
# Writes systemd/<escaped path>.mount for every line of persistent-paths (run
# after editing persistent-paths; the units are committed).
#
#   make-units.sh --dropins DIR   instead writes DIR/<service>.d/meteor-persist.conf
#
# The drop-ins make each service in $require need the mounts it precedes:
# Before= only orders, so without them Docker would start on the root slot (and
# lose its data at the next swap) when a mount failed. Network and login
# services only wait for the mounts: a device must stay reachable. The image
# build (scripts/os-image/build-mender-ab.sh) writes them into its overlay.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
require=" docker.service containerd.service meteorcli.service meteorcli-helper.socket "

if [[ "${1:-}" == "--dropins" ]]; then
  out="${2:?--dropins needs a directory}"
  while read -r path _ before; do
    [[ -n "$path" && "$path" != \#* ]] || continue
    for svc in $before; do
      [[ "$require" == *" $svc "* ]] || continue
      conf="$out/$svc.d/meteor-persist.conf"
      if [[ ! -f "$conf" ]]; then
        mkdir -p "$out/$svc.d"
        printf '# A/B OS images: do not start without the persistent paths (make-units.sh).\n[Unit]\n' >"$conf"
      fi
      printf 'RequiresMountsFor=%s\n' "$path" >>"$conf"
    done
  done <persistent-paths
  exit 0
fi

rm -f systemd/*.mount
grep -v '^#' persistent-paths | while read -r path dir before; do
  [[ -n "$path" ]] || continue
  unit="$(systemd-escape --path --suffix=mount "$path")"
  cat >"systemd/$unit" <<UNIT
# A/B OS images: $path is a bind mount of /data/meteorcli/$dir, so it is the
# same before and after an OS update (docs/fleet/os-updates.md). Made by
# packaging/os-image/common/make-units.sh from persistent-paths.
[Unit]
Description=Persistent $path (A/B OS image)
DefaultDependencies=no
RequiresMountsFor=/data
Requires=meteorcli-ab-persist.service
After=meteorcli-ab-persist.service
ConditionPathExists=/usr/lib/meteorcli/os-image.json
Before=local-fs.target $before

[Mount]
What=/data/meteorcli/$dir
Where=$path
Type=none
Options=bind

[Install]
WantedBy=local-fs.target
UNIT
done
