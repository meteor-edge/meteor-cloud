# Flashing devices

How to flash a device so that it can take apps **and** full OS updates later, without
reflashing. For how OS updates work, see [OS updates](os-updates.md).

## Choose the image

| You want | Flash |
| --- | --- |
| Apps only | A stock Raspberry Pi OS with meteorcli ([first boot](../../src/device-plane/agent-go/packaging/firstboot/README.md)) |
| Apps and OS updates | An **A/B image** (Mender by default), built with `build-mender-ab.sh` |

Decide at the start. A stock device never receives OS updates ("does not run an A/B OS
image"), and the only way to make it A/B is to flash it again, which erases it.

**Match the board, not the name.** The image's board (`raspberrypi4_64`,
`raspberrypi5_64`, ...) must be the hardware's. Device names and host names do not count:
a device called `raspberrypi5-...` can be a Pi 4. Check the hardware on the device:

```bash
tr -d '\0' </proc/device-tree/model      # Raspberry Pi 4 Model B Rev 1.5
```

Each board has its own mender-convert configuration (U-Boot and firmware differ between a
Pi 4 and a Pi 5), so each board needs its own image and its own `.mender` files later.

## Storage

- **Card size:** 16 GB at least, 32 GB recommended. Both root slots, the boot partition
  and the data partition must fit (see below). 8 GB is too small for A/B.
- **Card quality:** an A1/A2 card from a known brand, or an industrial (pSLC) card for
  devices in the field. An OS update writes a whole root slot each time.
- **Power:** the official power supply. Low voltage while a slot is being written or
  during the trial boot is the most common cause of a damaged card.

## Size the partitions when you build

An A/B card has four partitions. Their sizes are set when the image is built and **cannot
change on a deployed device**: the running root partition cannot be shrunk while it is
mounted, and both slots must stay the same size. Changing them means flashing again.

| Partition | Size | Holds |
| --- | --- | --- |
| boot | 512 MiB | firmware, U-Boot and its environment |
| root A | `METEOR_ROOTFS_MB` | the running OS, or the fallback |
| root B | `METEOR_ROOTFS_MB` | the other one |
| data (`/data`) | the rest of the card (it grows on first boot) | meteorcli's state and identity, Docker images and volumes, **downloaded OS images** |

Two rules decide `METEOR_ROOTFS_MB`:

1. **Every future OS version must fit in a slot.** Leave room to grow: about 1.5 times what
   the root filesystem uses today (`df -h /` on the golden device).
2. **`/data` must hold an OS image while the apps run.** A download needs the `.mender`
   file's size (about the compressed root filesystem) plus 512 MiB free, on top of the
   apps' Docker images and data.

| Card | `METEOR_ROOTFS_MB` | `/data` (about) |
| --- | --- | --- |
| 16 GB | 4096 (the default) | 6 GiB |
| 32 GB | 6144 | 17 GiB |
| 64 GB | 8192 | 43 GiB |

Example of getting it wrong: a 16 GB card built with 5.7 GiB slots for a root filesystem
that uses 3.7 GiB leaves 2.3 GiB on `/data`. A 1 GiB OS update then barely fits, and a few
app images can make it refuse to download ("insufficient_space").

```bash
cd src/device-plane/agent-go
METEOR_ROOTFS_MB=4096 scripts/os-image/build-mender-ab.sh --image golden.img \
  --artifact-name meteor-os-1.0 --version 1.0 --board raspberrypi4_64 --os trixie \
  --mender-convert ~/src/mender-convert
```

## Prepare the golden image

- Build it from one base (same Raspberry Pi OS release, same packages) for the whole fleet,
  and keep it in version control or an artifact store with its version.
- Run `meteorcli-prepare-image.sh` on the golden device before you capture it. It removes
  the device's identity: enrollment, keys, state, saved Wi-Fi networks, SSH host keys,
  machine-id, cloud-init state, shell history and logs. Without it, every card flashed from
  the image would claim to be the same device.
- Use a recent meteorcli in the image. An agent that predates OS updates cannot report the
  A/B image, so the device is skipped until meteorcli is updated (see below).
- Keep the `.img` and the `.mender` of every version you ship: the `.img` flashes new
  devices, the `.mender` updates the ones in the field.
- Upload the `.mender` of the **flashed** version too, as an `os_update`, and deploy it once
  (to a test device) before the first OS deploy of the fleet. Rollback of a device's first OS
  deploy returns it to that Deploy; without it there is nothing to roll back to ([rolling back](os-updates.md#rolling-back-a-deploy)).

## Flash

- **Meteor Imager** (recommended) writes the image and the card's settings (`.meteorenv`:
  server, enrollment key, Wi-Fi, host name, user, SSH) in one step.
- Any other tool works with the uncompressed `.img` (Raspberry Pi Imager with "Use custom",
  `bmaptool`, `dd`). Then copy the settings file to the boot partition yourself
  ([settings file](device-settings-file.md)). Leave Raspberry Pi Imager's own OS
  customisation off and use the settings file, which meteorcli applies on every image.
- Check the image's checksum before you flash, and let the tool verify the write.
- Label each card with the image version and board.

## Check the first boot

1. Approve the device in the console (or use an auto-approve rule, see
   [enrollment requests](device-request-enrollment.md)).
2. On the device page, **Full OS updates** must say *Supported* with the engine and board.
   *Unknown* means the agent is too old to report it: update meteorcli (*Update agent*).
3. On the device:

   ```bash
   sudo meteorcli os status            # engine, image, slot
   sudo fw_printenv upgrade_available  # 0: nothing waits for a commit
   df -h /data                         # room for an OS image plus 512 MiB
   ```

4. Test one OS update on a spare device (or a spare card) before the fleet: it should
   reboot into the other slot and commit within the commit timeout.

## Updating an older agent on an A/B card

A card flashed with an older meteorcli runs an A/B image but does not say so: deploys of OS
updates skip it with "does not run an A/B OS image". Update meteorcli first (*Update agent*
in the console), then deploy the OS update again. A
device that failed a deploy for a fixable reason (for example space) needs a new deploy;
it does not retry the same one.

## Flashing a device again

- Everything on the card is erased, `/data` included: the device's identity, app data and
  Docker volumes. Back up app data first.
- The device record stays in the console. Allow the device to register again
  ([device registration](device-registration.md), *allow re-registration*), or delete the
  old record.
- Apps come back from their Deploys once the device is enrolled and targeted again.

## Don't

- Don't flash an image built for another board.
- Don't resize or repartition the card of a deployed device; flash it again with new sizes.
- Don't change the root filesystem by hand (`apt install`, edits in `/etc`): the next OS
  update replaces the slot. Put changes in the golden image, or in an app.
- Don't cut the power while the device shows an OS update in progress. Mender returns to
  the previous OS if the new one does not commit, but a damaged card is not rolled back.
