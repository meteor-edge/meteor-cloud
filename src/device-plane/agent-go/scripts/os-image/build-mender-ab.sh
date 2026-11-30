#!/usr/bin/env bash
# Turn a prepared MeteorCloud OS image into a Mender A/B image (the default OS
# engine) and its first .mender update. docs/fleet/os-updates.md, "Building images".
#
#   1. Make a golden image as today (packaging/firstboot/README.md): a card with
#      Docker, meteorcli and meteorcli-prepare-image.sh, backed up to a .img.
#   2. scripts/os-image/build-mender-ab.sh --image golden.img --artifact-name meteor-os-1.0 \
#        --version 1.0 --board raspberrypi4_64 --mender-convert ~/src/mender-convert
#   3. Upload deploy/meteor-os-1.0.img as an os_image artifact (Meteor Imager
#      flashes it) and, for devices already on an A/B image, meteor-os-1.0.mender
#      as an os_update artifact behind an os_image release.
#
# Needs a checkout of mender-convert (Apache-2.0, https://github.com/mendersoftware/mender-convert,
# tested with 5.3.1) and Docker. Boards: any mender-convert config; Raspberry Pi 4/5
# images are configs/raspberrypi/raspberrypi4_64_config and raspberrypi5_64_config.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
agent="$(cd "$here/../.." && pwd)"
image="" name="" version="" board="raspberrypi4_64" convert="" config="" out="$PWD/deploy"

usage() {
  sed -n '2,17p' "$0" | sed 's/^# \{0,1\}//'
  echo "Options: --image FILE --artifact-name NAME --version V [--board B] --mender-convert DIR [--board-config FILE] [--out DIR]"
}
while [[ $# -gt 0 ]]; do
  case "$1" in
    --image) image="$2"; shift 2 ;;
    --artifact-name) name="$2"; shift 2 ;;
    --version) version="$2"; shift 2 ;;
    --board) board="$2"; shift 2 ;;
    --mender-convert) convert="$2"; shift 2 ;;
    --board-config) config="$2"; shift 2 ;;
    --out) out="$2"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "unknown option $1" >&2; usage >&2; exit 2 ;;
  esac
done
die() { echo "build-mender-ab: $*" >&2; exit 1; }
[[ -f "$image" ]] || die "--image: no such file"
[[ "$name" =~ ^[A-Za-z0-9][A-Za-z0-9._+-]{0,127}$ ]] || die "--artifact-name must match [A-Za-z0-9][A-Za-z0-9._+-]*"
[[ -n "$version" ]] || die "--version is required"
[[ "$board" =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$ ]] || die "--board is a board name such as raspberrypi4_64"
[[ -x "$convert/docker-mender-convert" ]] || die "--mender-convert: not a mender-convert checkout"
if [[ -z "$config" ]]; then
  config="configs/raspberrypi/${board}_config"
fi
[[ -f "$convert/$config" ]] || die "no mender-convert board config $config (pass --board-config)"

# The overlay goes into both root slots: the image description, the persistence
# units and script, and a masked Mender daemon (the agent drives Mender).
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
overlay="$work/overlay"
pkg="$agent/packaging/os-image"
install -D -m 0644 /dev/null "$overlay/usr/lib/meteorcli/os-image.json"
sed -e "s|@ENGINE@|mender|" -e "s|@ARTIFACT_NAME@|$name|" -e "s|@VERSION@|$version|" -e "s|@BOARD@|$board|" \
  "$pkg/common/os-image.json.in" >"$overlay/usr/lib/meteorcli/os-image.json"
install -D -m 0755 "$pkg/common/meteorcli-ab-persist" "$overlay/usr/lib/meteorcli/meteorcli-ab-persist"
install -m 0644 "$pkg/common/persistent-paths" "$overlay/usr/lib/meteorcli/persistent-paths"
install -d "$overlay/etc/systemd/system/local-fs.target.wants" "$overlay/etc/systemd/system/multi-user.target.wants"
for unit in "$pkg"/common/systemd/*; do
  install -m 0644 "$unit" "$overlay/etc/systemd/system/"
  ln -sf "../$(basename "$unit")" "$overlay/etc/systemd/system/local-fs.target.wants/$(basename "$unit")"
done
install -m 0644 "$agent/packaging/meteorcli-os-guard.service" "$overlay/etc/systemd/system/"
ln -sf ../meteorcli-os-guard.service "$overlay/etc/systemd/system/multi-user.target.wants/meteorcli-os-guard.service"
for unit in mender-updated.service mender-authd.service mender-client.service; do
  ln -sf /dev/null "$overlay/etc/systemd/system/$unit"
done

# The seed binary: what /usr/local/bin/meteorcli is made from on first boot.
# Taken from the golden image itself, so the image's agent version is kept.
mnt="$work/mnt"
mkdir -p "$mnt"
loop="$(sudo losetup --show -fP "$image")"
trap 'sudo umount "$mnt" 2>/dev/null || true; sudo losetup -d "$loop" 2>/dev/null || true; rm -rf "$work"' EXIT
sudo mount -o ro "${loop}p2" "$mnt"
[[ -x "$mnt/usr/local/bin/meteorcli" ]] || die "the image has no /usr/local/bin/meteorcli (prepare it first)"
install -D -m 0755 "$mnt/usr/local/bin/meteorcli" "$overlay/usr/lib/meteorcli/meteorcli"
sudo umount "$mnt"
sudo losetup -d "$loop"

mkdir -p "$convert/input/meteor"
cp "$image" "$convert/input/meteor/golden.img"
rm -rf "$convert/input/meteor/overlay"
cp -a "$overlay" "$convert/input/meteor/overlay"
cp "$pkg/mender/meteor_config" "$convert/input/meteor/meteor_config"
(
  cd "$convert"
  ./docker-build
  MENDER_ARTIFACT_NAME="$name" ./docker-mender-convert \
    --disk-image input/meteor/golden.img \
    --config "$config" \
    --config input/meteor/meteor_config \
    --overlay input/meteor/overlay
)
mkdir -p "$out"
cp "$convert"/deploy/golden-*.img "$out/$name.img" 2>/dev/null || cp "$convert"/deploy/*.img "$out/$name.img"
cp "$convert"/deploy/golden-*.mender "$out/$name.mender" 2>/dev/null || cp "$convert"/deploy/*.mender "$out/$name.mender"
sha256sum "$out/$name.img" "$out/$name.mender"
echo "Upload $out/$name.img as os_image (flash) and $out/$name.mender as os_update (OS release, engine mender, artifact_name $name)."
