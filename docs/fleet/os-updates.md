# OS updates (A/B)

MeteorCloud updates the **whole operating system** of a device, not only its apps, with
an **A/B** scheme: the new OS is written to a spare root partition (slot) while the device
keeps running. The device reboots into it once, checks that it works, and keeps it. If
anything goes wrong **before the new OS is kept**, it boots the old OS again, and a device
is never left half-updated. The limits depend on the engine: Kairos keeps any OS that
reached userspace (MeteorCloud's checks then roll it back, see [Safety nets](#safety-nets)),
and a Kairos rollback lasts past the next reboot only when the previous OS is known
([Mender or Kairos](#mender-or-kairos)). Once an OS is committed, going back is a new
update: deploy the older version.

OS updates are an artifact kind, `os_update`, deployed with the normal
[Deployments](deployments.md): the same targeting, rollout strategies, failure budget,
signatures and history as apps. There is no separate OTA server.

| You want to… | Use |
| --- | --- |
| Update an app (container, Compose, systemd service) | A normal Deploy of an app artifact ([Artifacts](artifacts.md)) |
| Patch the OS: kernel, firmware, Debian packages, Docker itself | A Deploy of an `os_update` artifact (this page) |
| Set up a new device | Flash an A/B image with Meteor Imager (an `os_image` **artifact**, see [Flashing devices](flashing.md)) |

## When to use OS updates

- **Fleets you cannot reach by hand.** A bad OS update rolls itself back; a bad
  `apt upgrade` over SSH can leave a device that never comes back.
- **Security patching of the base OS** (kernel, OpenSSL, Docker) on a schedule, phased
  across the fleet with a failure budget.
- **Identical devices.** Every device on `meteor-os-2.0` runs byte-for-byte the
  same OS. Changes made by hand on a device are discarded by the next update.
- **Regulated or unattended sites** that need a record of which OS each device ran and when.

Stock devices (Raspberry Pi OS + `meteorcli` installed by hand) keep working exactly as
before: they receive app Deploys and are skipped by OS updates. A device takes OS
updates only after it has been flashed with an A/B image.

## How it works

```
 control plane                          device (agent, root helper, OS engine)
 ─────────────                          ─────────────────────────────────────
 os_update deploy ──signed desired──▶  1 downloading   .mender to /data (resumable, SHA-256 checked)
 deploy (phased)                        2 installing    engine writes the spare slot
                                        3 rebooting     report sent, then reboot into the new slot
                                        4 verifying     booted the new name? state on /data? apps healthy?
            ◀── in_sync (committed) ──  5 committed     engine makes the new slot permanent
            ◀── rolled_back ──────────    or rolling_back → reboot into the old slot
```

1. The agent sees an `os_update` item for workload `os` in its desired software. It checks
   the organization's Ed25519 signature first ([Signed updates](signed-updates.md)).
2. **Download** (Mender): the `.mender` file goes to `/var/lib/meteorcli/artifacts` on the
   data partition. Interrupted downloads resume with `Range` requests (S3/R2/GCS storage;
   filesystem storage restarts from the beginning). The agent first checks that the file
   fits with 512 MiB to spare. Kairos pulls an OCI image by digest instead.
3. **Install:** the root helper runs the engine in a short-lived systemd unit
   (`meteorcli-os-install`). Mender: the helper first makes the downloaded file root-owned
   and read-only, and checks it (a regular file that no process still has open for writing,
   the signed SHA-256). Kairos: `kairos-agent upgrade` pulls the OCI image pinned by its
   digest, with a short-lived pull credential for the organization's registry. The engine
   writes the inactive slot and arms the bootloader to try it **once**.
4. **Reboot:** the agent sends its report first, then asks the helper to reboot.
5. **Verify** on the new OS, within `commit_timeout_seconds` (default 600):
   - the device booted the update's `artifact_name` (otherwise the bootloader already fell
     back: reported `rolled_back`, "The new OS did not boot");
   - the agent reached the control plane (it only runs after fetching its desired software);
   - `/var/lib/meteorcli`, `/etc/meteorcli` and `/usr/local/bin` are on persistent storage:
     not on the root filesystem, and not on a filesystem a reboot empties (tmpfs, an
     overlay);
   - no app that was healthy before the update is unhealthy now. The agent checks the apps
     it has **installed** (not a revision that became desired during the swap), skips apps a
     user stopped, and first reinstalls an app the swap lost (a systemd unit lives on the
     root filesystem) from the Deploy it keeps on `/data`. An app removed in the meantime
     does not count.
6. **Commit** (Mender) makes the new slot permanent; the downloaded file is deleted. Kairos
   needs no commit: a boot that reached userspace is good.
7. If a check still fails when the timeout runs out, the agent rolls back and reboots
   into the previous OS, and reports `rolled_back` with the reason.

While the OS is being swapped, other Deploys for the device wait (`pending`, "Waiting for
the OS update to finish."), and `update_agent` actions are refused. An OS update also waits
for a running agent update to finish, also when that update started during the download.
Both checks run under one lock (`os-admission.lock` in the state directory), so the two
can never start together.

### Safety nets

| What fails | What happens |
| --- | --- |
| The new kernel does not boot | U-Boot's boot counter returns to the old slot; reported `rolled_back` |
| The new OS boots but the network or agent is broken | Nothing commits it. `meteorcli-os-guard` (a root unit run at every boot) arms a timer for the commit timeout + 5 minutes that rolls back and reboots. On Kairos it reboots only once the fallback entry is selected; until then it retries every minute |
| An app breaks on the new OS | The health check fails; rolled back after the commit timeout. On Kairos the agent keeps trying to select the previous OS before it reboots |
| Power loss during download or install | The state is in `/var/lib/meteorcli/state/os-update.json`. The agent resumes the download; after an install it asks the engine first: the new OS already runs (verify it), the image is staged (reboot), or nothing happened (install again) |
| Power loss during `verifying` | Each boot of the new OS gets a full commit window |
| `os-update.json` is damaged | It never reads as "no update": apps and agent updates stay held. An uncommitted Mender trial is rolled back to the committed OS; with nothing pending the device keeps what it runs and the hold ends |
| A temporary error (registry credential, Kairos re-pin, a resumed download with a bad prefix) | Retried in later cycles (up to 20) before the update fails |
| The agent restarts or is updated during the swap | Not possible: agent updates are refused while the OS is swapped |
| A Deploy is cancelled or replaced mid-download | The download is dropped. Once installing has begun, the device finishes the update first, and the new Deploy is reported `updating` until its own update ends |

The agent itself is **not** part of the OS image's lifecycle: it lives on the data
partition (`/usr/local` is persistent). An OS rollback never changes the agent version, and
an agent update (`update_agent`) never changes the OS.

## Mender or Kairos

Two **OS engines** do the A/B work on the device. The engine is a property of the image the
device was flashed with: an OS update names its engine, and the control plane sends it only to
devices that run that engine (`capabilities.os.engine`).

| | **Mender** (default) | **Kairos** (optional) |
| --- | --- | --- |
| Base OS | Your own Raspberry Pi OS / Debian golden image, converted with `mender-convert` | A Kairos image (Debian, Ubuntu, Alpine, openSUSE… flavours) built `FROM` a Kairos base |
| Release artifact | A `.mender` file (artifact type `os_update`) | An OCI image in the MeteorCloud registry, pinned by digest |
| Boards | Raspberry Pi 4 and 5, most boards `mender-convert` supports, x86 | Raspberry Pi 3 and 4 (**not Pi 5**), x86_64, some others |
| Root filesystem | Read-write by default; read-only + RAM overlay is the hardening step ([below](#filesystem-protection)) | Read-only, `/etc` and `/var` reset at every boot (built in) |
| Commit | Explicit, by the agent after its checks | Automatic once userspace is reached |
| Rollback | Permanent (the bootloader switches back) | One boot only; the agent then re-installs the previous image to make it permanent |
| Update size | Full root filesystem (compressed) | Image layers |
| Build pipeline | Shell + `mender-convert` in Docker | `docker build` |
| What you change to update | Rebuild the golden image | A Dockerfile |

**Choose Mender when:**
- the fleet is on **Raspberry Pi 5**, or you need a board Kairos does not support;
- you already have a Raspberry Pi OS golden image (Meteor Imager's normal flow) and want
  the same OS with A/B added, not a new distribution;
- the OS should look like a normal Debian system to people who debug devices;
- you want a commit decided by MeteorCloud's own checks (apps healthy, server reachable),
  not by "the system booted".

**Choose Kairos when:**
- you want an **immutable** OS from day one, with `/etc` reset at every boot and no
  configuration drift;
- the team already builds images with Dockerfiles and a container registry, and wants
  OS updates to be container images (layers, `docker push`, same registry as apps);
- devices are x86_64 or Raspberry Pi 3/4, and you can live with the one-boot rollback
  (the agent makes it permanent, which needs the previous OS to be known: deploy
  OS updates through MeteorCloud from the first update on).

When unsure, start with **Mender**: it is the default, covers every supported board, and
keeps the Raspberry Pi OS your devices run today.

## OS update artifacts

An OS update is an artifact of kind `os_update` whose settings (install defaults) describe
the OS. In the console they live under **Artifacts → OS updates**, which has both ways to add
one and a **Deploy OS update** button on each. (OS images, the next tab, are only flashed.)

**Mender**: **Upload .mender** with the file that `mender-convert` made. The server reads the
file's header as it arrives: `artifact_name` and the boards (`device_type`) come from the file,
so there is nothing to type. Give the other settings only to change them; an `artifact_name`
that is not the file's is refused (`artifact_name_mismatch`). A file that is not a Mender
artifact is refused as an OS update (`not_a_mender_artifact`), and a `.mender` file is refused
as an OS image (`mender_artifact_is_os_update`). With the API:

```bash
curl -H "Authorization: Bearer $TOKEN" \
  -F kind=os_update -F name=meteor-os -F version=2.0 \
  -F 'spec={"min_agent_version": "0.6.0"}' \
  -F file=@meteor-os-2.0.mender \
  "$API/api/v1/organizations/$ORG/artifacts"
```

The header must be in the first 4 MiB of the file (it always is: the payload comes last) and
compressed with gzip or xz (`mender-artifact`'s default is gzip). Servers on Python 3.14 or
later also read zstd.

**Kairos**: push the image to the organization's registry. The push makes a `docker`
artifact (`meteor-os` `2.0`); in **OS updates**, **From registry image (Kairos)** picks it and
the name it boots as. With the API, add a version of it as an OS update:

```bash
curl -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"version": "2.0", "kind": "os_update",
       "spec": {"engine": "kairos", "artifact_name": "meteor-os-2.0"}}' \
  "$API/api/v1/organizations/$ORG/artifacts/<id of the pushed version>/versions"
```

| Setting | Meaning |
| --- | --- |
| `engine` | `mender` (default) or `kairos`. Must be the engine of the devices' image |
| `artifact_name` | The name the new OS reports once it runs (Mender: read from the `.mender` file; Kairos: the image's `os-image.json`, or `KAIROS_ARTIFACT` on a stock Kairos image). The device keeps the update only when it booted this name |
| `compatible_device_types` | Board names (`capabilities.os.device_type`, Mender's `device_type`; read from a `.mender` file unless given). Empty: any board with the engine |
| `min_agent_version` | Devices with an older `meteorcli` are skipped |
| `commit_timeout_seconds` | 60–3600 (default 600). Time the new OS has to pass its checks |

Rules: a Mender update is an uploaded file; a Kairos update is an image in the organization's
registry, and its reference and digest come from the artifact (the Deploy's settings carry
`registry: meteorcloud`, `image` and `image_digest`). A Deploy may change
`compatible_device_types`, `min_agent_version` and `commit_timeout_seconds`, but not `engine`
or `artifact_name`. The workload key is always `os`; no app may use the name `os`. An OS update
cannot have a public URL.

## Deploying

**Which devices can take OS updates:** the device page's overview shows **Full OS updates**:
*Supported* with the engine, board and running OS (and any OS update in progress) on an A/B
image, *Not supported* on a stock image, or *Unknown* for an agent that does not report it.
The agent sends this as `capabilities.os_updates` in every heartbeat.

Deploy an OS update like any other artifact ([Deployments](deployments.md)). Devices are
**skipped**, with the reason in the deploy's device list, when:

- they never reported an A/B image ("does not run an A/B OS image") — unlike app kinds, a
  device that never reported capabilities is skipped too;
- their engine is not the update's engine;
- their board is not in `compatible_device_types`;
- their agent is older than `min_agent_version`;
- another OS update is still running on them;
- Kairos: the image in the registry is built for another architecture than the device's
  (when the registry knows the image's platforms). A `.mender` artifact is checked by the
  Mender client itself (`device_types_compatible`) and by `compatible_device_types`.

The deploy wizard shows the same skips before you deploy, except the Kairos architecture
check (the wizard does not know the registry's platforms; the server skips those devices when
the deploy starts).

Use a **phased** rollout for OS updates: a canary device or two, then batches, with a
failure budget that pauses the deploy. A device takes a few minutes and one or two reboots.
Each device shows the phase (`downloading`, `installing`, `rebooting`, `verifying`,
`rolling_back`) on its Software tab while the update runs.

### Rolling back a Deploy

**Rollback** on the Deploy page works for OS updates like for apps
([deployments](deployments.md#pause-resume-cancel-rollback)): each device installs the OS
it had before this Deploy, reboots into it, and checks and commits it like any OS update.
The device's own automatic rollback (an OS that does not boot or does not pass the check)
needs no button; Rollback is for an OS that committed but that you want gone.

- **A device's first OS deploy:** the device ran the OS it was flashed with. Rollback returns
  it to the newest earlier Deploy of an `os_update` whose `artifact_name` and engine match
  what the device reported running when the Deploy started. Upload the `.mender` that
  `build-mender-ab.sh` made together with the flashed `.img` and deploy it (to a test device,
  for example) **before** the first OS deploy of the fleet.
- Without such a Deploy, Rollback leaves the device as is and says why (`422
  no_previous_deployment` when no device can go back). Deploy that OS's `os_update` artifact
  to go back.
- Rollback needs the Deploy to be finished or paused. The rollback Deploy downloads and
  installs the older image, so it takes as long as an update.

To go back to an older OS by hand, deploy the older version: it is a normal update in the
other direction (a newer revision of the `os` workload).

## Building images

Before you build, size the partitions and plan the flashing: see
[Flashing devices](flashing.md) (board, card, slot and `/data` sizes, first-boot checks).

The image files are in `src/device-plane/agent-go/packaging/os-image/`, the build scripts
in `src/device-plane/agent-go/scripts/os-image/`.

### Mender (default)

1. Make a golden image as today ([first-boot image](../../src/device-plane/agent-go/packaging/firstboot/README.md)):
   Raspberry Pi OS (Bookworm or Trixie), Docker, `meteorcli`, then
   `meteorcli-prepare-image.sh`, and back it up to a `.img`.
2. Convert it (from the agent's directory):

   ```bash
   cd src/device-plane/agent-go
   scripts/os-image/build-mender-ab.sh --image golden.img \
     --artifact-name meteor-os-1.0 --version 1.0 --board raspberrypi4_64 --os bookworm \
     --mender-convert ~/src/mender-convert      # a checkout of mender-convert 5.3.1
   ```

   `--board raspberrypi3_64`, `raspberrypi4_64` or `raspberrypi5_64` with `--os bookworm` or
   `trixie` picks mender-convert's `configs/raspberrypi/uboot/debian/raspberrypi<N>_<os>_64bit_config`;
   other boards need `--board-config`. Each root slot is `METEOR_ROOTFS_MB` MiB (default
   4096); `METEOR_ARTIFACT_COMPRESSION` is `gzip` (default), `lzma` or `none`. Versions and
   names may use letters, digits and `._+-`.

   This adds the image description (`/usr/lib/meteorcli/os-image.json`), the persistence
   units, the guard unit and a seed copy of `meteorcli`, masks the Mender daemon, and runs
   `mender-convert` with `packaging/os-image/mender/meteor_config`. Out come
   `meteor-os-1.0.img` and `meteor-os-1.0.mender`.
3. Upload the `.img` as an `os_image` artifact (Meteor Imager flashes it on new devices),
   and each later `.mender` as an `os_update` artifact to deploy.

Mender runs **standalone**: the agent calls `mender-update install`, `commit` and
`rollback`. No Mender server or account is involved, and the Mender daemon is masked.

### Kairos (optional)

```bash
make agent-go-build                 # from the repository root
cd src/device-plane/agent-go
scripts/os-image/build-kairos.sh --base quay.io/kairos/debian:<tag>-core-arm64-rpi4-<version>@sha256:<digest> \
  --artifact-name meteor-os-2.0 --version 2.0 --board raspberrypi4_64 \
  --tag <registry>/<namespace>/meteor-os:2.0 --push
```

The Dockerfile (`packaging/os-image/kairos/Dockerfile`) adds Docker, `meteorcli`, its units
and `os-image.json`; `oem/90_meteor.yaml` keeps the agent's state across updates. Install a
first device with Kairos' own tools (an installer ISO or AuroraBoot image built from the
same OCI image); later versions go out as `os_update` artifacts with `engine: kairos`.

**A stock Kairos install** (an official Kairos image, `meteorcli` added afterwards with the
install script) takes OS updates too. Without `os-image.json` the agent reads Kairos' own
`/etc/kairos-release` (older releases: the `KAIROS_*` keys in `/etc/os-release`). The running
OS is named by `KAIROS_ARTIFACT`, or `KAIROS_IMAGE_LABEL`, or `kairos-<flavor>-<version>`.
The board comes from `KAIROS_MODEL` (`rpi4` → `raspberrypi4_64`, `rpi3` →
`raspberrypi3_64`), or from `KAIROS_TARGETARCH` on generic images. The device overview shows
**Supported: A/B (Kairos)**. An OS update's `artifact_name` must be the name the new image
reports: our build's `--artifact-name`, or the new image's `KAIROS_ARTIFACT` for another
stock image.

## Persistence

Both root slots are disposable: an update replaces everything on them. What must survive is
on the data partition:

| Path on the device | Kept in | Why |
| --- | --- | --- |
| `/usr/local` (the `meteorcli` binary) | `/data/meteorcli/usr-local` | The agent updates itself independently of the OS |
| `/etc/meteorcli` | `/data/meteorcli/etc` | Agent configuration |
| `/var/lib/meteorcli` | `/data/meteorcli/var-lib` | Identity, state, downloaded artifacts, app credentials |
| `/var/lib/meteorcli-helper` | `/data/meteorcli/helper` | WireGuard and Wi-Fi state |
| `/var/lib/docker`, `/var/lib/containerd` | `/data/meteorcli/docker`, `…/containerd` | Containers, images, volumes |
| `/etc/NetworkManager/system-connections` | `/data/meteorcli/nm-connections` | Wi-Fi profiles: a device must stay online after the update |
| `/home` | `/data/meteorcli/home` | Users' files and SSH keys |

On Mender images each line is a bind mount unit (`packaging/os-image/common/persistent-paths`
→ `systemd/*.mount`), prepared by `meteorcli-ab-persist` on first boot from the image's own
copy. Docker, containerd and the agent **require** their mounts (`RequiresMountsFor=`
drop-ins): if a mount fails they do not start, instead of writing to the disposable root
slot. NetworkManager and logins only wait for the mounts, so a device stays reachable.
`meteorcli-ab-persist` fails when its path list is missing or a directory cannot be seeded.
On Kairos the same paths are `CUSTOM_BIND_MOUNTS` in `/run/cos/custom-layout.env`
(`/usr/local` and `/home` are persistent on Kairos already). The agent refuses to commit an
OS where its own directories are not persistent.

Not kept: anything else written to the root filesystem, such as packages installed by hand
with `apt`, files in `/etc` outside the list, `/var/log` (journald). App **systemd units**
written by the agent are reinstalled by the agent from the Deploy it keeps on `/data`
during the check of the new OS. Users added with the *Add user* action (and their sudo
rules) are not kept (known limitation): on Mender they must be added again after an OS
update; on **Kairos**, where `/etc` is rebuilt from the image at every boot, they are lost
at **every reboot**, not only after an OS update.

**The device's identity files are not kept yet:** `/etc/ssh/ssh_host_*` (the SSH host keys),
`/etc/machine-id` and the hostname come from the new slot. After an OS update, SSH warns
that the host key changed: check the new key (on the console, or with
`ssh-keyscan` over the device's WireGuard address) before you accept it, and never turn the
warning off for a whole fleet. Tools keyed on `machine-id` see a new machine.

Storage formats on `/data` must stay readable by the previous OS, because a rollback runs
the old OS on the new data: do not change Docker's storage driver or make other one-way data
migrations in an OS update.

## Filesystem protection

| Level | What | Mender | Kairos |
| --- | --- | --- | --- |
| Update integrity | Org-signed SHA-256 of every OS image, re-checked by the root helper | Yes | Yes (OCI digest) |
| Tampering does not last | Each update rewrites the whole slot | Yes | Yes |
| Read-only OS between updates | Root mounted read-only with a RAM overlay | Hardening step: enable overlayroot in the golden image | Built in |
| Provable integrity | Secure boot + dm-verity, encrypted data | Custom work, on request | Trusted Boot (not on Raspberry Pi) |

Devices report how the root is mounted in `capabilities.os.root_mode` (`ro-overlay`, `ro`,
`rw`). The agent never needs a writable root: it writes only to `/var/lib/meteorcli` and
`/run/meteorcli`, and the root helper runs only its allowlisted operations.

## On the device

```bash
meteorcli os status            # engine, running OS, slot, update in progress, root mode
journalctl -u 'meteorcli-os-*'  # the engine's own output (install, commit, rollback)
journalctl -u meteorcli-os-guard
```

`meteorcli os exec` and `meteorcli os guard` are run by the root helper and by systemd; do
not run them by hand.

## Security notes

- The root helper accepts an OS install only for a regular file in the agent's artifacts
  directory with the exact SHA-256 the agent passed, or an OCI reference pinned by digest.
  It never takes a URL or an arbitrary path. Registry passwords go to the engine on stdin
  and into a temporary 0600 Docker config, never on a command line or in the audit log.
- The org signing key that signs app Deploys also signs OS updates. Whoever can sign for
  the organization can change the OS of its devices: protect deploy permissions
  accordingly. A separate offline OS key (Mender artifact signing with `ArtifactVerifyKey`
  in the image) can be added on top without changing this design.
- `meteorcli os exec` opens the image without following links (a FIFO or device is
  refused), makes it root-owned and read-only through that open file, hashes it, and gives
  the engine the same open file (`/proc/<pid>/fd/<n>`): renaming another file into place
  after the check changes nothing, and the file can no longer be opened for writing. A file
  that a process still has open for writing from before is refused (the kernel grants a read
  lease only when there is no writer). No copy is made, so the update needs the image's size
  plus the 512 MiB reserve on the data partition, not twice the image. Mender artifact
  signing adds a check that does not trust the `meteor` account at all.

## Limits

- One OS update per device at a time; app updates wait during the swap.
- An OS image needs room on the data partition: its size plus a 512 MiB reserve. Size the
  data partition for the largest image you will ship plus that reserve.
- Filesystem artifact storage serves downloads without `Range`: an interrupted download of
  a large `.mender` starts over. Use S3/R2/GCS storage for large fleets.
- Kairos does not support Raspberry Pi 5.
- The Kairos architecture check needs the image's platforms in the registry catalog; when
  nobody knows them, the device is not skipped.
- A Kairos device may pull the OS it last installed until it reports the new one
  installed, so a rollback can re-install it from another repository.
- Before relying on a new board or base OS, run one update and one forced rollback on real
  hardware (pull the power during `verifying`).

## See also

- Contract: [device agent v1](../../contracts/device-agent-v1.md) (`os_image`, `capabilities.os`, report `phase`)
- Design notes: [OS engines plan](../future/os-engines-plan.md)
- [Signed updates](signed-updates.md) · [Rollback](rollback.md) · [Licensing](../licensing.md)
