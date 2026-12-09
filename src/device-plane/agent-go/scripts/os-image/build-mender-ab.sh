#!/usr/bin/env bash
# Turn a prepared MeteorCloud OS image into a Mender A/B image (the default OS
# engine) and its first .mender update. docs/fleet/os-updates.md, "Building images".
#
#   1. Make a golden image as today (packaging/firstboot/README.md): a card with
#      Docker, meteorcli and meteorcli-prepare-image.sh, backed up to a .img.
#   2. (in src/device-plane/agent-go)
#      scripts/os-image/build-mender-ab.sh --image golden.img --artifact-name meteor-os-1.0 \
#        --version 1.0 --board raspberrypi4_64 --os bookworm --mender-convert ~/src/mender-convert
#   3. Upload deploy/meteor-os-1.0.img as an os_image artifact (Meteor Imager
#      flashes it) and, for devices already on an A/B image, meteor-os-1.0.mender
#      as an os_update artifact (engine mender, artifact_name meteor-os-1.0) to deploy.
#
# Needs a checkout of mender-convert 5.3.1 (Apache-2.0,
# https://github.com/mendersoftware/mender-convert) and Docker. --board
# raspberrypi3_64/4_64/5_64 with --os bookworm or trixie picks
# configs/raspberrypi/uboot/debian/raspberrypi<N>_<os>_64bit_config; any other
# board needs --board-config. Sizes: METEOR_ROOTFS_MB (each root slot, MiB,
# default 4096), METEOR_ARTIFACT_COMPRESSION (gzip, lzma or none).
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
agent="$(cd "$here/../.." && pwd)"
image="" name="" version="" board="raspberrypi4_64" osrel="bookworm" convert="" config="" out="$PWD/deploy"

usage() {
  sed -n '2,21p' "$0" | sed 's/^# \{0,1\}//'
  echo "Options: --image FILE --artifact-name NAME --version V [--board B] [--os bookworm|trixie] --mender-convert DIR [--board-config FILE] [--out DIR]"
}
while [[ $# -gt 0 ]]; do
  case "$1" in
    --image) image="$2"; shift 2 ;;
    --artifact-name) name="$2"; shift 2 ;;
    --version) version="$2"; shift 2 ;;
    --board) board="$2"; shift 2 ;;
    --os) osrel="$2"; shift 2 ;;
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
# Values go into os-image.json as they are: only characters JSON and sed keep.
[[ "$version" =~ ^[A-Za-z0-9][A-Za-z0-9._+-]{0,63}$ ]] || die "--version must match [A-Za-z0-9][A-Za-z0-9._+-]*"
[[ "$board" =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$ ]] || die "--board is a board name such as raspberrypi4_64"
[[ -x "$convert/docker-mender-convert" ]] || die "--mender-convert: not a mender-convert checkout"
if [[ -z "$config" ]]; then
  [[ "$osrel" =~ ^(bookworm|trixie)$ ]] || die "--os must be bookworm or trixie"
  # Match the board last: BASH_REMATCH holds the captures of the latest match.
  [[ "$board" =~ ^raspberrypi([345])_64$ ]] ||
    die "no known mender-convert config for --board $board: pass --board-config"
  config="configs/raspberrypi/uboot/debian/raspberrypi${BASH_REMATCH[1]}_${osrel}_64bit_config"
fi
[[ -f "$convert/$config" ]] || die "no mender-convert board config $config (pass --board-config)"
rootfs_mb="${METEOR_ROOTFS_MB:-4096}"
compression="${METEOR_ARTIFACT_COMPRESSION:-gzip}"
[[ "$rootfs_mb" =~ ^[0-9]+$ && "$rootfs_mb" -ge 1024 ]] || die "METEOR_ROOTFS_MB must be a size in MiB, at least 1024"
[[ "$compression" =~ ^(gzip|lzma|none)$ ]] || die "METEOR_ARTIFACT_COMPRESSION must be gzip, lzma or none"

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
for unit in "$pkg"/common/systemd/*.mount "$pkg"/common/systemd/*.service; do
  install -m 0644 "$unit" "$overlay/etc/systemd/system/"
  ln -sf "../$(basename "$unit")" "$overlay/etc/systemd/system/local-fs.target.wants/$(basename "$unit")"
done
# Drop-ins: Docker, containerd and the agent need their persistent mounts.
bash "$pkg/common/make-units.sh" --dropins "$overlay/etc/systemd/system"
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
sudo rm -rf "$convert/input/meteor/overlay"
cp -a "$overlay" "$convert/input/meteor/overlay"
# mender-convert copies the overlay with its owners: made by this user, it would
# give /, /etc, /usr and /usr/lib to uid 1000 (pi on the device). systemd-tmpfiles
# then refuses the "unsafe path transition" from a root not owned by root, so
# /run/meteorcli is never made and the agent cannot open agent.sock.
sudo chown -R 0:0 "$convert/input/meteor/overlay"
# The converter runs in Docker and sees only its config files: the resolved
# sizes and names go into the staged config, not the environment.
# IMAGE_ROOTFS_SIZE=-1 makes each root slot fill its partition; the partitions
# come from the total, so it holds two slots, the boot and the data partition
# (which grows to the end of the card on first boot).
{
  cat "$pkg/mender/meteor_config"
  echo
  echo "# Set by build-mender-ab.sh."
  echo "MENDER_STORAGE_TOTAL_SIZE_MB=\"$((2 * rootfs_mb + 640))\""
  echo "IMAGE_ROOTFS_SIZE=\"-1\""
  echo "MENDER_ARTIFACT_COMPRESSION=\"$compression\""
  echo "DEPLOY_IMAGE_NAME=\"$name\""
} >"$convert/input/meteor/meteor_config"
# A fresh output directory: only this conversion's files can be picked up.
deploy="$work/deploy"
mkdir -p "$deploy"
(
  cd "$convert"
  ./docker-build
  DEPLOY_DIRECTORY="$deploy" MENDER_ARTIFACT_NAME="$name" ./docker-mender-convert \
    --disk-image input/meteor/golden.img \
    --config "$config" \
    --config input/meteor/meteor_config \
    --overlay input/meteor/overlay
)
one() { # the single file matching $1 in $deploy
  local found=("$deploy"/$1)
  [[ ${#found[@]} -eq 1 && -f "${found[0]}" ]] || die "expected one $1 from mender-convert, found: ${found[*]}"
  printf '%s' "${found[0]}"
}
mkdir -p "$out"
cp "$(one '*.img')" "$out/$name.img"
cp "$(one '*.mender')" "$out/$name.mender"
sha256sum "$out/$name.img" "$out/$name.mender"
echo "Upload $out/$name.img as os_image (flash) and $out/$name.mender as os_update (engine mender, artifact_name $name) to deploy."
