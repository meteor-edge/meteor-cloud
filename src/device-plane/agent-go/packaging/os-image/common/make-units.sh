#!/usr/bin/env bash
# Writes systemd/<escaped path>.mount for every line of persistent-paths.
# Run after editing persistent-paths; the units are committed.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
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
