# OS engines: safe A/B OS updates (plan)

Status: **implemented** (2026-11-30). How to use it: [OS updates](../fleet/os-updates.md). This page is the design record; the code is the reference. Replaces [Mender-friendly OS A/B](mender-friendly-os-ab.md), which assumed a Mender server.

### As built: where the code differs from this plan

- **One image file**, `/usr/lib/meteorcli/os-image.json` (`engine`, `artifact_name`, `version`, `board`), replaces `os-engine.json` and `os-release.json`. Its presence is the opt-in: there is **no `os_updates` flag**.
- **Kairos ships now** as the optional engine (adapter, Dockerfile, `oem/90_meteor.yaml`, re-pin after rollback), not later. Mender stays the default.
- **Persistence** uses systemd bind mount units generated from `A/packaging/os-image/common/persistent-paths`, seeded by `meteorcli-ab-persist`, instead of fstab lines. The journal, `machine-id`, hostname, SSH host keys, timesync and fake-hwclock state are **not** persisted yet (§4 rows 10–13, 17–18).
- **Not built yet:** `meteorcli helper restore` (users from *Add user* are lost on an OS update; app systemd units are reinstalled by the agent during verification), read-only root with a RAM overlay (§15 L2; `root_mode` is reported), maintenance windows, cancel narrowing by phase (§6.4), forced phased rollouts, `Range` on filesystem-storage downloads, the image lint and QEMU CI, the image-pipeline version gate (§ R3: nothing reads `data_migration_ack` or compares Docker/containerd versions yet), Meteor Imager labelling.
- **Everything below this section is the original proposal** (2026-11-30, before the code). Where it says something "is implemented", "has no code" or names a milestone, read it as the plan at that time; this section and [OS updates](../fleet/os-updates.md) describe what exists.
- A cancelled OS release still finishes a swap that has begun (`osupdate.Manager.Resume`).

Paths below are shortened: `A/` = `src/device-plane/agent-go/`, `CP/` = `src/control-plane/`, `IMG/` = `../meteor-imager/`. Every claim about today's code cites `path:line`. Anything not checked in code or on hardware is marked **UNVERIFIED**.

## Summary

- OS updates become a new release kind, `os_image`, run by the existing **native** deployment provider. There is no Mender server, now or later. The old Mender provider stub is deleted.
- On the device, an **OS engine** writes the inactive slot, switches the bootloader, then commits or rolls back. MeteorCloud owns everything else: rollout, health gate, timeouts, reporting.
- Engine #1 is the Mender client (`mender-update`, Apache-2.0) in standalone mode. The root helper runs it as a separate program in a short-lived systemd unit. The agent gets no new Go modules.
- The engine is a property of the flashed image (`/usr/lib/meteorcli/os-image.json` in the rootfs). Devices report it as `capabilities.os`. Deploys skip devices that don't match, using the existing skip path.
- **Persistence contract:** the agent binary, identity, state, config, Docker data and the rest live on `/data` and are never rolled back. `/usr/local` (where the agent binary lives) is persistent on both engines, so an OS rollback never rolls back the agent.
- Images: golden Pi OS → `mender-convert` with a MeteorCloud config and overlay → `.img` (Meteor Imager) + `.mender` (Deploys). The trust chain is the existing org Ed25519 signature over `artifact_sha256`.
- Filesystem protection (§15): mount options from M1; a read-only OS with a RAM overlay, the same model as Kairos, in M5; secure boot and dm-verity only on request.
- Kairos fits later as a second engine: same interface, `ExplicitCommit=false`, OCI source. No Kairos code in this phase.
- Milestones: **M0** spike on Pi 4/Pi 5 hardware, **M1** persistence and image recipe, **M2** agent OS updater behind a flag, **M3** control plane, **M4** console and docs, **M5** hardening. Roughly 11–14 weeks for one developer.

### Checked against the six decisions

None of the decisions is blocked. Two need adjusting:

1. **"Exec through the root helper" (decision 2).** The helper's sandbox can't run `mender-update`: it has no `CAP_SYS_ADMIN` or `CAP_SYS_RAWIO`, `PrivateDevices=yes`, `ProtectSystem=true`, and `~@mount @raw-io` (`A/packaging/meteorcli-helper.service:20-45`). The fix is the pattern `update.start` already uses: the helper launches a short-lived (transient) systemd unit with only the extra rights it needs (`A/internal/helper/update.go:36-87`). The helper keeps its tight sandbox.
2. **"Exact sudoers scope" (asked in item 3).** The agent doesn't use sudo to reach the helper. It uses a socket-activated Unix socket restricted to the meteor uid (`A/packaging/meteorcli-helper.socket:8-11`, `A/internal/helper/server.go:53-57`). The scope is therefore the helper's op allowlist plus the transient unit's properties (§3.3), not a sudoers rule. No new sudoers file is added.

Risky but not blocking: Pi OS (Bookworm/Trixie) through `mender-convert` with U-Boot on Pi 4, and anything on Pi 5. Both are **UNVERIFIED** and get a hardware spike (M0) before M1 starts.

---

## Verified facts

| # | Fact (from the brief) | Result | Evidence |
|---|---|---|---|
| 1 | Agent paths `/etc/meteorcli/config.json`, `/var/lib/meteorcli/{identity,state,artifacts,compose,app-credentials}`, `/run/meteorcli`, binary `/usr/local/bin/meteorcli` | **Confirmed, with corrections** | `A/internal/config/paths.go:37-41,83,87-89`. The binary path is not in the config package; it is hard-coded in `A/internal/helper/update.go:16`, `A/internal/cli/updater.go:27`, `A/packaging/install/install.sh:41`, `A/packaging/meteorcli.service:16-17`. tmpfiles creates only `/etc/meteorcli`, `/var/lib/meteorcli/{,identity,state,artifacts}`, `/run/meteorcli`, not `compose/` or `app-credentials/` (`A/packaging/tmpfiles.d/meteorcli.conf:2-8`). **Missing from the list:** helper state `/var/lib/meteorcli-helper` (WireGuard `wg0.conf`, Wi-Fi state) (`A/internal/helper/ops.go:95`, `A/internal/helper/wireguard.go:156`) and `/etc/meteorcli/engine.json`, which is the **container** engine (docker/podman), not an OS engine (`A/internal/config/engine.go:16-30`) |
| 2 | Helper writes app units to `/etc/systemd/system` and rules to `/etc/sudoers.d` | **Confirmed** | `A/internal/helper/ops.go:94`; unit install `A/internal/helper/systemd.go:40-102`; `users.add` writes `90-meteorcli-<user>` (`A/internal/helper/users.go:185,217`). The helper also writes NetworkManager profiles to `/etc/NetworkManager/system-connections` (`ops.go:95`) and `authorized_keys` into user homes (`users.go:266-269`) |
| 3 | `meteorcli updater` swaps `/usr/local/bin/meteorcli` and keeps `meteorcli.previous` | **Confirmed** | Staging and swap `A/internal/update/updater.go:103,176-218`; rollback `:316-336`; health gate `:225-312`; sandbox `ReadWritePaths=/usr/local/bin /var/lib/meteorcli` (`A/internal/helper/update.go:36-52`) |
| 4 | Docker uses the default data root; containerd at `/var/lib/containerd` | **Confirmed by absence** | Agent packaging sets no `data-root`. The only `daemon.json` is server-side Ansible, log rotation only (`deploy/ansible/roles/docker/tasks/main.yml:61-72`). containerd's path is the package default (**UNVERIFIED** on a device) |
| 5 | Deploys skip devices based on reported capabilities | **Confirmed, with a correction** | `CP/app/deployments/service.py:93-97,189-222,417-485`. **Correction:** a device that never reported capabilities is *not* skipped (`service.py:197-198`). `os_image` needs a stricter rule (§2.3). Skip reasons are free text in `last_error`, not an enum (`service.py:471-474`) |
| 6 | Phased rollout, failure budget, cancel, rollback, signed desired software, sha256-checked download exist | **Confirmed, with corrections** | Rollout and budget `CP/app/deployments/rollout.py:276-378`; cancel `service.py:790-831`; rollback `service.py:961-1088`; signing `CP/app/deployments/software_service.py:33-45`, `A/internal/signing/verifier.go:20-21,128-145`; sha256 `A/internal/deploy/artifacts.go:71-74`. **Corrections:** device timeouts exist only for phased deploys (`CP/app/deployments/schemas.py:45-95`). Rollback re-deploys each device's previous release; it is not a device-level undo (`service.py:995-1001`) |

Other facts found that shape the design:

| Fact | Evidence |
|---|---|
| No minimum-agent-version gating anywhere; gating is by capability flags only | `CP/app/deployments/service.py:189-222`; `CP/app/device_actions/service.py:342-356` |
| No check that an artifact's `device_types` match the target devices | `CP/app/artifacts/models.py:57-61`; nothing in `deployments/` |
| No HTTP Range / resumable download on either side; a failed download is deleted | `A/internal/deploy/artifacts.go:66`; `CP/app/artifacts/router.py:186-201` |
| The agent's download has a 30 min total limit and a 5 min stall limit | `A/internal/api/download.go:20-23` |
| No free-space check before a deploy artifact download (the updater has one) | `A/internal/update/updater.go:178-184` vs `A/internal/deploy/artifacts.go:27-92` |
| No per-device serialisation; the last write wins per `(device, workload_key)` | `CP/app/deployments/software_models.py:95`; `software_service.py:158-196` |
| Release `kind` and artifact `type` are non-native enums (String(32)) with no CHECK constraint, so new values need no migration | `CP/alembic/versions/0001_initial.py:430-441,688` |
| Artifact type `os_image` already exists. It is the only type that may be `published` (public Imager list) | `CP/alembic/versions/0001_initial.py:456`; `CP/app/artifacts/models.py:96-99`; `CP/app/artifacts/public_router.py` |
| Upload limit is 8 GiB, single-shot | `CP/app/core/config.py:329-332` |
| The helper's sandbox blocks block devices, mounts and `/boot` writes | `A/packaging/meteorcli-helper.service:20-45` |
| The agent itself blocks `@reboot @mount` and writes only `/var/lib/meteorcli /run/meteorcli` | `A/packaging/meteorcli.service:36,41,62` |
| State files: flat JSON, `version` field, unknown keys kept, no migration framework | `A/internal/state/store.go:25-26,43-135` |
| First-boot grow requires root to be the last partition, else warns and skips | `A/packaging/firstboot/meteorcli-settings.sh:468-514` (warning at `:499`) |
| `meteorcli-settings.sh` looks for config in `METEORCFG`, then `/boot/firmware`, `/boot`, `/boot/efi` | `A/packaging/firstboot/meteorcli-settings.sh:21-22,66,79` |
| `.cursor/rules/third-party-licensing.mdc` does not exist; `AGENTS.md:78` and `docs/licensing.md:88` point to it | directory listing of `.cursor/rules/` |
| The agent does not read `machine-id` | `grep machine-id A/internal` returns nothing |

---

## 1. Release model

### 1.1 Kind and artifact type

- Add `ReleaseKind.OS_IMAGE = "os_image"` (`CP/app/releases/kinds.py:16-19`).
- Add a **new artifact type `os_update`** for `.mender` files. `REQUIRED_ARTIFACT_TYPE[OS_IMAGE] = OS_UPDATE` (`kinds.py:23-27`).
  - **Why not reuse `os_image`:** that type already means "flashable image, may be published to the public Imager list" (`0001_initial.py:456`). A `.mender` must never appear there, and the existing CHECK constraint enforces that for free.
  - No migration is needed: both columns are non-native String(32) enums (`0001_initial.py:430-441,688`). Add the values to the Python enums, `console/src/api/fleet/types.ts:36,38`, and `contracts/`.
- Workload key: the reserved constant `"os"`.
  - `workload_key_from_spec` (`kinds.py:242-248`) returns `"os"` for `os_image`.
  - Validators for `docker.container_name` and `docker_compose.project_name` reject `"os"`. That keeps one OS row per device in `DeviceSoftware` (`software_models.py:95`).
  - `_reject_kind_change` (`service.py:592-612`) then guards the key.

### 1.2 `OsImageSpec`

| Field | Type | Rule |
|---|---|---|
| `engine` | `Literal["mender","kairos"]` | Only `mender` is accepted in this phase (422 `os_engine_not_supported` for `kairos`). The enum stays open for later |
| `artifact_name` | str ≤128 | Mender's artifact name. It must equal the name in the `.mender` header. The device reports it back as "booted version" |
| `os_version` | str, release version regex (`CP/app/releases/schemas.py:14`) | Display version (e.g. `2026.12.0`) |
| `compatible_device_types` | list[str], 1–32 | Mender `device_type` strings (e.g. `raspberrypi4_64`). Defaults to the header's `artifact_depends.device_type` |
| `min_agent_version` | semver str | Default: the first agent version that ships OS support |
| `commit_timeout_seconds` | int 120–3600, default 600 | Budget for the post-reboot health gate (§3.5) |
| `reboot` | `{"mode": "immediate"}` | M5 adds `"window"` (§6.3) |
| `flash_image_artifact_id` | uuid, optional | The matching `.img` (`os_image` artifact) for the console and the Imager |
| `oci_ref` | str, Kairos only (later) | Must pin a digest (`@sha256:`). Then `release.artifact_id` is null, which is already allowed (`CP/app/releases/models.py:17-71`) |

- `health_check` (allowed on every kind today, `docs/fleet/releases.md:36-37`) is **rejected** for `os_image`. The commit gate replaces it.
- The signed payload already includes `kind`, `spec`, `artifact_id` and `artifact_sha256` (`software_service.py:33-45`). So `engine`, `artifact_name` and `oci_ref` are covered by the org signature with no signing change.

### 1.3 Validation

- **On upload of an `os_update` artifact** (`CP/app/artifacts/service.py:223-266`), parse the `.mender` header. A `.mender` is a tar containing `version`, `manifest` and `header.tar*` with `header-info` (**UNVERIFIED** member names per Mender artifact format v3; verify in M0).
  - Store `metadata.mender = {artifact_name, device_types, payload_types, compression, signed}`.
  - Reject anything that is not format v3 with a `rootfs-image` payload.
  - The parse reads only the first tar members, never the payload.
- **On release create** (`CP/app/releases/service.py:181-195`):
  - the artifact type is `os_update`;
  - `artifact_name` and `compatible_device_types` are a subset of the header's values;
  - `min_agent_version` parses.
  - Unique on (org, kind, name, version) as today (`models.py:60-67`).

### 1.4 API and console

- The Releases API needs no new routes; `kind=os_image` filtering works (`CP/app/releases/router.py:16-86`). `ReleaseResponse` shape is unchanged; the spec carries the fields.
- Console (`console/src/components/releases/CreateReleaseDialog.tsx`, `releaseArtifacts.ts`):
  - an "OS image" kind;
  - the artifact picker filters to `os_update`;
  - name and device types are prefilled from `metadata.mender`;
  - an "OS" badge on `ReleasesPage.tsx`;
  - a link to the paired `.img`.

---

## 2. Device capability reporting

### 2.1 What the agent reports

A new optional `capabilities.os` object, set by `A/internal/heartbeat/heartbeat.go:159-172` and declared in `A/internal/api/routes.go:82-95`:

```json
"os": {
  "engine": "mender",               // from /usr/lib/meteorcli/os-image.json (image property)
  "engine_version": "5.0.1",        // mender-update --version
  "device_type": "raspberrypi4_64", // /data/mender/device_type
  "booted": "meteor-pios-2026.12.0",// mender-update show-artifact
  "active_slot": "a",               // a|b, from the root= device
  "pending": false,                 // a trial boot is awaiting commit
  "data_free_bytes": 12884901888,   // statfs of /data (ArtifactsDir lives there)
  "explicit_commit": true           // engine capability (false for Kairos later)
}
```

- `deploy_kinds` (`A/internal/deploy/runtimes.go:24-52`) gains `"os_image"` **only** when the engine probe succeeds. Stock single-root devices keep reporting no `os` and no `os_image`.
- **Probe cost:** cached state comes from the agent's `os-update.json` plus one `os.state` helper call at startup and after each OS phase change, not every heartbeat.

### 2.2 Contract changes (`contracts/schemas/agent/`)

All changes are additive:

- `common.json` `deploy_kind` enum `:183-191`: add `os_image`.
- `common.json` `capabilities` `:384-438`: add the `os` object. The server already stores unknown keys (`:385`).
- `software_report_item` `:277-349`: add optional `phase` enum `downloading|installing|awaiting_reboot|rebooting|verifying|committing|rolling_back`, for the console only. Device status mapping stays driven by `sync_status`.
- `mqtt/events.json`: no schema change. Events are `deploy.<status>` as today (`A/internal/deploy/reports.go:218-238`), plus `os.rebooting` and `os.rolled_back` as `type` values.
- `contracts/device-agent-v1.md:62-90`: document `capabilities.os` and the `os` workload.

### 2.3 Skipping devices

The existing mechanism is reused: `unsupported_reason()` and `missing_feature()` in `CP/app/deployments/service.py:189-222`, skip handling at `:417-485`. A new `os_image_skip_reason(device, release)` returns, in order:

1. No capabilities at all → `"The device has not reported an OS engine yet."` For `os_image` this is **strict**, unlike `:197-198`: never flash a device that hasn't told us it is A/B.
2. `os_image` not in `deploy_kinds` → the existing text at `:201`.
3. No `capabilities.os` → `"Not an A/B device. Reflash with an A/B image to get OS updates."`
4. `os.engine != spec.engine` → `"The device's OS engine is {x}, the release needs {y}."`
5. `os.device_type not in compatible_device_types` → `"Release is not built for {device_type}."` (code `image_platform_mismatch`, already used at `:422-428`).
6. `agent_version < min_agent_version` → the `agent_update_needed` code (`:422-428`). A small semver comparison is added to the control plane (the agent's rules are at `A/internal/update/version.go:16-48`, including `0.0.0-edge.N`).
7. `os.booted == spec.artifact_name` and not `force` → `ALREADY_INSTALLED_REASON` (`:100`).
8. The `os` row is `updating` from another deploy → `"An OS update is already running on this device."` `force` does not override this.
9. `data_free_bytes < artifact.size_bytes + 512 MiB` → `"Not enough free space on /data for this OS image."`

If every device is skipped, the request fails with 422, as today (`:431-432`).

---

## 3. Agent design

### 3.1 Packages

- `A/internal/osengine` (**root side**, used by the helper and the guard):
  - the `Engine` interface;
  - `mender` adapter (exec `mender-update`);
  - `none`;
  - `Detect()`, which reads `/usr/lib/meteorcli/os-image.json`.
- `A/internal/osupdate` (**agent side**, user `meteor`):
  - state machine, resumable download, commit gate;
  - talks to `osengine` only through helper ops.
- `A/internal/deploy/reconcile.go:31-110` sends the `os` item to `osupdate.Manager` before app items. It is not a `runtime.Runtime` (`A/internal/deploy/runtime/runtime.go:89-94`), because `Apply` can't span a reboot.

### 3.2 `osengine.Engine`: what Mender and Kairos have in common

```go
type Engine interface {
    Name() string                  // "mender" | "kairos"
    Caps() Caps                    // {ExplicitCommit bool; Sources []string /* "file","oci" */}
    State(ctx) (State, error)      // {EngineVersion, DeviceType, Booted, ActiveSlot, Pending}
    Install(ctx, src Source, progress func(pct int)) error // write inactive slot, arm ONE trial boot
    Commit(ctx) error              // make the trial boot permanent; ErrAutoCommit if the engine has none
    Rollback(ctx) error            // arm the previous slot; the caller reboots
}
type Source struct{ File, SHA256, OCIRef string }
```

The reboot request is not in the engine. `Install` success means "reboot needed", and the agent uses the existing `power.reboot` op (`A/internal/helper/ops.go:276-285`).

**Mender adapter.** `install <file|URL>`, a manual reboot, `commit` and masking `mender-updated` are confirmed in [standalone deployment](https://docs.mender.io/artifact-creation/standalone-deployment). `rollback`, `show-artifact`, exit codes and the boot-counter behaviour are **UNVERIFIED** until M0:

| Method | Command | Notes |
|---|---|---|
| `State` | `mender-update show-artifact`, `cat /data/mender/device_type`, `fw_printenv upgrade_available mender_boot_part` | `Pending = upgrade_available==1` |
| `Install` | `mender-update install /var/lib/meteorcli/artifacts/<id>` | Standalone, from a local, already-verified file. Progress is parsed from stdout if available, else coarse. Exit status: success means reboot needed (check `--reboot-exit-code` semantics in M0) |
| `Commit` | `mender-update commit` | Run after the trial boot passes the gate |
| `Rollback` | `mender-update rollback` | Before the reboot, or on the trial boot |

The Mender daemons (`mender-updated`, `mender-authd`) are **masked** in the image. Nothing talks to a server.

### 3.3 Helper operations

Add four ops to the allowlist (`A/internal/helper/ops.go:198-246`). All of them:
- use the `decode` rules (`DisallowUnknownFields`, `ops.go:251-261`);
- are audited;
- refuse if `osengine.Detect()` doesn't match `params.engine`.

| Op | Params | How it runs | Timeout |
|---|---|---|---|
| `os.state` | `{}` | `systemd-run --wait --pipe --collect` transient unit (needs raw access to read the U-Boot env) | 30 s |
| `os.install` | `{engine, artifact_id (uuid), sha256 (hex64)}` | `systemd-run --unit=meteorcli-os-install --collect --no-block`, like `update.start` (`update.go:63-87`). Progress and result go to `/run/meteorcli-os/install.json` | start 10 s; unit `RuntimeMaxSec=60min` |
| `os.commit` | `{engine, expect_booted}` | transient unit, `--wait` | 60 s |
| `os.rollback` | `{engine}` | transient unit, `--wait` | 60 s |

**Scope: the helper builds every path itself and never accepts a path from the caller.**
- `os.install` reads only `ArtifactsDir/<artifact_id>`. It checks that the file is regular and not a symlink, then **re-hashes it and compares it with `sha256`** before running the engine.
- M5 adds verifying the signed desired item itself against the pinned keys in `state/signing-keys.json` (`A/internal/signing/verifier.go:27`). Then even a compromised `meteor` user cannot flash an unsigned image.

Transient unit properties for `os.*`:
- `ProtectSystem=strict`, `ProtectHome=yes`, `PrivateNetwork=yes`, `NoNewPrivileges=yes`;
- `ReadWritePaths=/data /var/lib/meteorcli/artifacts /run/meteorcli-os` (plus `/boot/firmware` **only if** the U-Boot env lives in a file there; M0 decides);
- `DevicePolicy=closed`, with `DeviceAllow=` for the root disk only (`/dev/mmcblk0*` rw, resolved from the root device at run time);
- `CapabilityBoundingSet=CAP_SYS_ADMIN CAP_SYS_RAWIO CAP_DAC_OVERRIDE CAP_FOWNER CAP_CHOWN`.

The exact set is confirmed with `systemd-analyze security` in M2. `test/systemd/run.sh:169-171` keeps the helper below 6.0.

No sudoers change. `A/packaging/sudoers.d/meteorcli-logs:1-5` is untouched.

### 3.4 Persisted state machine

`state/os-update.json` (store rules: `A/internal/state/store.go:25-135`; on `/data` through the bind mount, §4):

```
version, release_id, revision, artifact_id, sha256, engine, target (artifact_name),
from (booted before), from_slot, phase, phase_since, boot_id_at_reboot,
commit_deadline_mono (seconds after boot), attempts, pre_health {workload: health}, last_error
```

```
             (desired os item, signed)                                     ┌──────────► committed ─► in_sync
idle ─► downloading ─► installing ─► installed ─► rebooting ─► verifying ──┤
          │  resume      │ fail          │ (window)   │ booted≠target       └─ gate fail / deadline ─► rolling_back ─► rolled_back
          ▼              ▼               ▼            └──────────────────────────────────────────────► rolled_back
        failed         failed      awaiting_reboot                                              (bootloader already returned)
```

- **Downloading:** if the desired item changes, abort and delete the partial file. From `installing` on, the target is locked until a terminal state.
- **Installing → installed:** call `os.install` and poll `install.json`. Then capture `pre_health` (each applied workload's health, via the existing runtime `Check`).
- **Rebooting:** write `boot_id_at_reboot` and phase `rebooting` (fsync), report `phase=rebooting`, then call `power.reboot`.
- **Verifying** (the first agent start with a new `boot_id`):
  - `booted == target` → gate (§3.5);
  - `booted == from` → the bootloader rolled back → `rolled_back`.
- **Committed:** delete the `.mender`; clear the state to `idle` after the report is acknowledged (outbox, `A/internal/state/outbox.go:25-124`).

### 3.5 Commit gate (health checks after reboot)

All checks must pass within `commit_timeout_seconds`, counted on the monotonic clock from agent start, because NTP may not have synced yet:

1. `os.state`: `booted == target` and `pending == true`.
2. At least one heartbeat to the cloud returned 2xx. This proves network, TLS, identity and config survived.
3. Persistence self-check (new `doctor` check, `A/internal/doctor/doctor.go`):
   - identity file present and device id unchanged;
   - `/var/lib/meteorcli`, `/etc/meteorcli`, `/var/lib/docker` are mount points backed by `/data`;
   - `/usr/local` is a persistent mount (bind from `/data` on Mender, COS_PERSISTENT on Kairos).
4. The container engine answers (`docker.ps`) if the device had `docker: true` before.
5. Every applied workload is `healthy`, or was not `healthy` in `pre_health` (only regressions block). Reuses runtime `Check` (`runtime/runtime.go:23-26`).

- **Pass:** `os.commit` (retry ×3) → report `in_sync`.
- **Fail or deadline:** `os.rollback` → `power.reboot` → on the next boot `booted == from` → report `rolled_back` with the failed check in `last_error` (≤500, `A/internal/deploy/reports.go`).

### 3.6 When the agent or device dies

| Phase | Agent crash / power cut | What happens |
|---|---|---|
| downloading | Restart | Resume from the `.partial` file (§3.7) |
| installing | Restart | The bootloader is still on the old slot (Mender switches only at the end). Run `os.rollback` to clear Mender's in-progress store, then reinstall. **UNVERIFIED**; M0 power-cut test |
| installed | Restart | `os.state.pending == true` → continue to reboot |
| rebooting | Power cut mid-boot | U-Boot boot counter: a second boot of an uncommitted slot returns to the old slot (Mender `bootlimit`, **UNVERIFIED** on Pi OS U-Boot) |
| verifying | Agent crash-loops or hangs | **`meteorcli-os-guard`**, a root oneshot in every image (`After=local-fs.target`, independent of the agent), reads `os-update.json`. In `rebooting`/`verifying` it arms `systemd-run --on-active=<deadline+120s> meteorcli os guard --expire`. On expiry, if the engine still reports `pending`, it runs `Rollback` and reboots. A kernel or userspace hang is caught by the hardware watchdog (`RuntimeWatchdogSec=30s` drop-in in the image) → reboot → the boot counter rolls back |
| committing | Crash after commit | On restart `pending == false` and `booted == target` → treat as committed |

The agent's systemd watchdog (`A/packaging/meteorcli.service:21,25`) still applies.

### 3.7 Resumable download into `/data`, with a disk check

Applies to `os_image` only first, in `A/internal/deploy/artifacts.go`; apps can opt in later.

- **Stable partial name:** `.<artifact_id>.partial` (today it is random and deleted on failure, `artifacts.go:27-66`).
- **Free-space check:** before starting or resuming, `statfs(ArtifactsDir).Bavail ≥ remaining + 512 MiB`, reusing the updater's helper (`A/internal/update/fetch.go:209-215`). If it fails → `failed`, `"Not enough space on /data"`.
- **Resume:** call `GET /api/v1/agent/artifacts/{id}/download` again to get a fresh presigned URL (TTL 900 s, `CP/app/core/config.py:339-342`), then send `Range: bytes=N-`.
  - On `206`, re-hash the existing prefix, then continue.
  - On `200`, restart from zero.
- **Timeouts:** no total timeout for `os_image`. The 5-minute stall timeout stays (`A/internal/api/download.go:20-23`). Up to 20 attempts with backoff.
- **Control plane:** add Range to the streamed path (`CP/app/artifacts/router.py:186-201`): `open(key, offset)` on the storage port (`CP/app/ports/storage.py:31-54`), `206` with `Content-Range`, `Accept-Ranges: bytes`. Presigned S3/MinIO URLs already accept Range (**UNVERIFIED** with the MinIO used in compose/Helm; test in M3).
- **Final checks:** SHA-256 against the signed `artifact_sha256` and the `X-Checksum-SHA256` header, as today (`artifacts.go:71-74`, `download.go:94-95`).

### 3.8 How results map to deploy reports

| OS phase | `sync_status` | `progress_percent` | Deploy device status (`CP/app/deployments/service.py:1236-1245`) |
|---|---|---|---|
| downloading | `updating` | 0–60 | updating |
| installing / installed | `updating` | 60–90 | updating |
| rebooting / verifying | `updating` | 90–99 | updating |
| committed and gate passed | `in_sync`, `health: healthy` | 100 | succeeded |
| rolled_back | `rolled_back` | — | failed (counts toward the failure budget) |
| failed before install | `failed` | — | failed |

App items received while the OS phase is in `installing..verifying` are reported `pending` with `last_error: "Waiting for the OS update to finish."` They reconcile after commit or rollback. **The agent applies no app changes during an OS swap.**

Agent self-update interlock:
- `update_agent` is refused while an OS phase is active (`A/internal/actions/update.go:28-101`).
- An OS install waits while `state/agent-update.json` is pending (`A/internal/update/outcome.go:27-31`).

### 3.9 How Kairos fits later (no code now)

Checked against the Kairos docs ([manual upgrade](https://kairos.io/docs/upgrade/manual/), [boot assessment](https://kairos.io/docs/upgrade/boot_assessment/), [image sources](https://kairos.io/docs/reference/image-sources/), [private registry auth](https://kairos.io/docs/advanced/private_registry_auth/)):

- **Install:** `kairos-agent upgrade --source oci:<registry>/<repo>@sha256:<digest>`.
  - Accepted source types: `oci`, `ocifile`, `dir`, `file`, `ssh`, `p2p`. Not `docker:`.
  - The registry credential comes from `$DOCKER_CONFIG/config.json`. There is no CLI flag for it.
  - The upgrade writes a new active image, and the old active becomes passive.
- **Commit:** there is none. A boot counts as good once it reaches `boot.before` (GRUB) or `boot-complete.target` (systemd-boot). So `Commit` returns `ErrAutoCommit`.
- **Rollback:** `kairos-agent bootentry --select fallback` + `reboot`. **It lasts one boot only.** Booted from passive, the bad image is still "active" and comes back on the next reboot.
  - To make a rollback permanent, the adapter must **re-pin**: once booted on the fallback, run `upgrade` with the *previous* image ref. That writes a new active from the known-good image, and no immediate reboot is needed.
  - This needs the previous digest: from the agent's applied record for `os` (`A/internal/deploy/applied.go:22-35` keeps the previous item) or from adoption (§6.5). **For Kairos, adoption becomes required**: without it, the first update after flashing can't be rolled back permanently.
- **Interface additions** (needed for Kairos, harmless for Mender): `Caps.ExplicitCommit` (Mender true, Kairos false) and `Caps.PersistentRollback` (Mender true, Kairos false → state machine phase `repinning`). `Source` gets `OCIRef` and a registry credential.
- **Booted identity:** engine-neutral. Every A/B image carries `/usr/lib/meteorcli/os-release.json` (`{"name","version","engine"}`, written at build time). The agent compares that with the release's `artifact_name`. Mender also cross-checks `mender-update show-artifact`; Kairos has `KAIROS_VERSION` in `/etc/os-release`.
- **Source integrity:** the digest in the signed spec replaces `artifact_sha256`. The engine pulls; the agent downloads nothing into `/data`. The registry credential comes from the existing pull-token endpoint (§14.6).
- The state machine (plus `repinning`), reports, control-plane skips and console are shared. Kairos adds an adapter, its own image recipe, and its own persistence list (§14.5).

---

## 4. Persistence contract

**Rule:** anything that identifies the device, carries its configuration, or holds user/app data lives on `/data` (mender-convert's data partition). Both rootfs slots are interchangeable, disposable images. Changing anything in the rootfs is an OS release.

Mechanism key:
- **bind** = `/etc/fstab` bind line in the image with `x-systemd.requires-mounts-for=/data`, so it is mounted before `local-fs.target`;
- **seed** = a copy shipped in the image and installed on first boot only;
- **restore** = re-created at boot by `meteorcli helper restore` (a root oneshot, `Before=meteorcli.service meteorcli-helper.socket`) from records on `/data`;
- **copy-at-install** = written into the new slot during install by a root-filesystem state script in `/etc/mender/scripts` (`ArtifactInstall_Leave_50_meteor-persist`). Standalone mode runs Download, ArtifactInstall, ArtifactCommit, ArtifactRollback and ArtifactFailure scripts, but not ArtifactReboot ([state scripts](https://docs.mender.io/artifact-creation/state-scripts)).

| # | Item | Today | Mender mapping | Mechanism | Must exist by | Kairos later |
|---|---|---|---|---|---|---|
| 1 | meteorcli binary (all of `/usr/local`) | `/usr/local/bin/meteorcli` (4 hard-coded places, fact 1) | `/data/usr-local` → `/usr/local` | bind + seed (below) | `meteorcli-settings.service` (sysinit, `A/packaging/firstboot/meteorcli-settings.service:6-18`). Add `RequiresMountsFor=/usr/local` | `/usr/local` is already persistent (COS_PERSISTENT) |
| 2 | Config `/etc/meteorcli` (`config.json`, `engine.json`, `docker/`, `ssh_user`) | rootfs | `/data/meteorcli/etc` | bind | before `meteorcli-settings.service` | persistent path |
| 3 | `/var/lib/meteorcli` (identity, state incl. `os-update.json` and `signing-keys.json`, artifacts, compose, app-credentials, outbox) | rootfs | `/data/meteorcli/lib` | bind | before `meteorcli.service` | persistent path |
| 4 | Helper state `/var/lib/meteorcli-helper` (WireGuard `wg0.conf`, Wi-Fi state) | rootfs (`ops.go:95`, `wireguard.go:156`) | `/data/meteorcli/helper` | bind | before `meteorcli-helper restore` | persistent path |
| 5 | App systemd units and their `wants` links | `/etc/systemd/system` (`ops.go:94`) | helper keeps a copy in `/var/lib/meteorcli-helper/units/` on install/remove | restore (reinstall + enable) | before `multi-user.target` | same |
| 6 | Users from `users.add`/`set_password`, their sudoers rule, homes and `authorized_keys` | `/etc/passwd`, `/etc/shadow`, `/etc/sudoers.d/90-meteorcli-*` (`users.go:185,217`), `~/.ssh` (`users.go:266`) | helper records user, groups and password hash in `/var/lib/meteorcli-helper/users.json` (0600); `/home` → `/data/home` | restore + bind | before `ssh.service` | same |
| 7 | Docker data `/var/lib/docker` | default (fact 4) | `/data/docker` | bind + `docker.service` drop-in `RequiresMountsFor` | before `docker.service` | persistent path |
| 8 | containerd `/var/lib/containerd` | default | `/data/containerd` | bind | before `containerd.service` | persistent path |
| 9 | NetworkManager profiles (helper Wi-Fi writes here) | `/etc/NetworkManager/system-connections` (`ops.go:95`) | `/data/etc/NetworkManager/system-connections` | bind | before `NetworkManager.service` | persistent path |
| 10 | `machine-id` | `/etc/machine-id`, emptied by prepare (`meteorcli-prepare-image.sh:228-237`) | stored at `/data/etc/machine-id` on first boot | copy-at-install | PID 1 reads it before any mount, so a bind is too late | Kairos persists it (**UNVERIFIED**) |
| 11 | Hostname, `/etc/hosts` | rootfs | `/data/etc/{hostname,hosts}` | copy-at-install | early boot | persistent path |
| 12 | SSH host keys | `/etc/ssh/ssh_host_*`, deleted by prepare (`:228-237`) | `/data/etc/ssh/`; image drop-in `sshd_config.d/10-meteor-hostkeys.conf` with `HostKey /data/etc/ssh/...`; keygen oneshot writes there | image config | before `ssh.service` | persistent path |
| 13 | Journal | `/var/log/journal` | `/data/log/journal`, `SystemMaxUse=200M` | bind | journald flushes after local-fs | persistent path |
| 14 | Mender store, `device_type` | — | `/data/mender` (mender-convert default symlink from `/var/lib/mender`, **UNVERIFIED**) | mender-convert | before any `os.*` op | n/a |
| 15 | Image properties: `/etc/fstab`, `/etc/docker/daemon.json`, `/usr/lib/meteorcli/os-image.json`, unit drop-ins, `mender.conf` | rootfs | **not persisted**; identical in both slots; change only via an OS release | — | — | same |
| 16 | cloud-init state | disabled by prepare (`:203-226`) | stays disabled on A/B images | — | — | — |
| 17 | Clock without a battery (`fake-hwclock`), timesync state | `/etc/fake-hwclock.data`, `/var/lib/systemd/timesync` | `/data/etc/fake-hwclock.data`, `/data/var/lib/systemd/timesync` | bind | before `fake-hwclock.service` / `systemd-timesyncd` | persistent path |
| 18 | NetworkManager runtime state (DHCP leases, device state) | `/var/lib/NetworkManager` | `/data/var/lib/NetworkManager` | bind | before `NetworkManager.service` | persistent path |
| 19 | Throw-away paths (lost at reboot by design) | `/tmp`, `/var/tmp`, `/var/cache`, `/var/lib/apt/lists`, `/var/lib/systemd/random-seed`, `/var/spool` | RAM: tmpfs, or the overlay's RAM layer (§15) | tmpfs | early boot | ephemeral by default |

**Binary and self-update on A/B: "`/usr/local` is persistent" on both engines.**
- Kairos mounts its persistent partition at `/usr/local`. Mender images bind `/data/usr-local` over `/usr/local`.
- So `/usr/local/bin/meteorcli`, `meteorcli.previous` and `.meteorcli.new` all live on persistent storage. **The updater, `update.start` and `install.sh` need no changes** (`A/internal/update/updater.go:103,176-218`, `A/internal/helper/update.go:16,36-52`, `A/packaging/install/install.sh:104-118`).
- That mount hides whatever the image has in `/usr/local`. So every A/B image ships a **seed** copy at `/usr/lib/meteorcli/meteorcli`, and `meteorcli-settings.sh` copies it to `/usr/local/bin/meteorcli` only when that file is missing (first boot). After that, the agent's own self-update owns the version.
- **Result:** an OS rollback never changes the agent version, and an agent rollback never changes the OS.
- An earlier draft used a symlink into `/data` and changes to the updater. The bind mount replaces it because it needs no agent code and works the same on Kairos.

**Read-only root:** mender-convert's rootfs is read-write by default. The contract doesn't need it read-only, but it also doesn't break if a later image mounts `/` read-only: everything writable is in the table above. Treat ad-hoc rootfs edits (`apt install` on the device) as lost on the next OS update; the docs (M4) say so.

---

## 5. Rollback safety

Rules (they go into `docs/fleet/os-updates.md` in M4 and into the pipeline checks in §7):

1. **R1: `/data` is never rolled back.** Whatever the new OS writes to `/data` before commit is still there after a rollback.
2. **R2: no forward-only migration before commit.**
   - The agent: no state-format migration while an OS phase is active. Moot in practice, since the agent binary doesn't change with the OS (§4).
   - OS components that write `/data` (Docker, containerd, NetworkManager, journald, Mender) must read data written by either neighbouring release.
3. **R3: pin storage formats in the image.**
   - `daemon.json` sets `"storage-driver": "overlay2"` and pins the image-store choice explicitly (`"features": {"containerd-snapshotter": false}`), so a Docker upgrade can't flip the default. Defaults for new installs change across Docker majors (**UNVERIFIED** per version).
   - Planned, **not built**: the pipeline should fail if Docker/containerd major.minor or the storage driver changes from the previous release manifest, unless the release is created with `data_migration_ack: true`; the console would show a red warning, and the forced-rollback drill (§10) must pass on that image. Until then the guide's rule applies: no one-way data migrations in an OS release.
4. **R4: Mender client version.** The previous and new images must use client versions that share the `/data/mender` store format. The pipeline compares versions (**UNVERIFIED** compatibility policy).
5. **R5: state files stay additive.** Already true by design (`A/internal/state/store.go:77-108`). New fields only; readers accept an older `version`.
6. **R6: clean up only after commit.** Delete the `.mender`, prune old images, etc. only in `committed`.
7. **R7: OS and agent updates never overlap** (§3.8).

---

## 6. Control plane flow

### 6.1 Creating an `os_image` deploy

`create_deployment` (`CP/app/deployments/service.py:387-590`):

- Expand targets as today (`schemas.py:14-23`) and apply §2.3 skips.
- **Rollout normalisation:** an `os_image` deploy is always run as a phased deploy.
  - `immediate` → one 100% phase. `batched` → phases, as today (`rollout.py:222-237`).
  - This gives `os_image` device timeouts and sweeper ticks on every strategy (`CP/app/deployments/sweeper.py:29-108`).
  - Defaults when unset: `pending_timeout_seconds = 7200`, `failure_threshold_percent = 10`.
  - The console proposes canary (1 device) → 10% → 100%.
- `set_desired_software` for workload `"os"` (`software_service.py:158-196`), then the MQTT `sync_desired` wake-up (`CP/app/adapters/native_deployment.py:52-86,247-257`).

### 6.2 Progress, budget, timeouts

- Reports flow as today: heartbeat → `apply_software_reports` → `sync_progress_from_software` (`CP/app/deployments/software_service.py:295-369`, `service.py:1220-1295`).
- `rolled_back` maps to failed (`:1236-1245`), so device-side rollbacks consume the failure budget and pause the deploy at the threshold (`rollout.py:321-332`).
- A device that goes silent through a reboot hits `timed_out` after `pending_timeout_seconds` (`rollout.py:291-300`). Timed-out counts as failed (`service.py:1110-1127`).

### 6.3 Reboot policy

- **M3:** `immediate` only (reboot right after install).
- **M5:** `window` = `{start: "02:00", end: "05:00", tz: "device"|IANA}`. The device installs, then waits in `awaiting_reboot` until the window opens. Deploys with a window require `pending_timeout_seconds ≥ 26 h`.
- **Possible later:** `manual` (wait for a console Reboot action, `CP/app/device_actions/router.py:50-55`).

### 6.4 Cancel

For `os_image`, cancel is narrower than the app semantics (`docs/fleet/deployments.md:95-105`):

- Stop activating new devices.
- Restore the previous desired release **only** for devices still in `pending`/`queued`, or reporting `phase=downloading`.
- Devices past `downloading` finish to `committed` or `rolled_back`, and the response lists them.
- **Why:** restoring the previous desired release on a device mid-install would make it immediately flash the old OS back after committing the new one.
- Planned in `NativeDeploymentProvider.cancel` (`native_deployment.py:88-160`) with a kind check; **not built yet**. Today a cancel drops a download, and a device past `downloading` still finishes its swap (`osupdate.Manager.Resume`).

### 6.5 Rollback of an OS deploy

- **Device-level rollback is automatic** (the commit gate).
- **Deploy-level rollback** (`service.py:961-1088`) means "install the previous OS release": a new forward deploy of the older `.mender` into the inactive slot. Same code path, no bootloader trick.
- Devices whose OS came from flashing have no `previous_desired_release_id` and are skipped (`:1080-1086`).
- **Proposed (M3, optional):** *adopt* the flashed OS. On a heartbeat with `capabilities.os.booted` matching an `os_image` release's `artifact_name` in the org, record it as the installed release of the `os` row. Then the first OS deploy has a previous release to roll back to. See open question 5.

### 6.6 Interaction with app deploys

- App deploys can be created while an OS deploy runs. Devices hold them `pending` until the OS phase ends (§3.8).
- Two OS deploys on one device are prevented by skip rule 8 (§2.3). If a second one still lands, the agent's target lock (§3.4) prevents a mid-flight switch.
- No global per-device lock is added. Serialisation is "one OS row per device" plus the agent's ordering.

### 6.7 Remove the Mender server path

- Delete `CP/app/adapters/mender_deployment.py` and the `"mender"` literal in `CP/app/core/config.py:219-222`.
- Remove the `"mender"` branch of the wiring in `CP/app/adapters/__init__.py:96-115` and its tests.
- Update the `OTAProvider` row in `docs/architecture.md:160`.
- Breaking config changes are fine before production. The replaceable-adapters rule (`.cursor/rules/replaceable-adapters.mdc:18`) also argues against keeping an unused stub.

---

## 7. Image pipeline

### 7.1 Layout and files

- New `A/packaging/os-image/mender/`:
  - `meteor_config` (mender-convert config fragment);
  - `overlay/` (files dropped into the rootfs);
  - `meteor-ab-modify.sh` (a modify hook run on the extracted rootfs);
  - `README.md`.
- New `scripts/os-image/build-mender-ab.sh`.
- `AGENTS.md:48` names `packaging/firstboot/` for OS image scripts; update it to name `packaging/os-image/` too.
- The golden image stays generic. **The same golden image can produce a stock `.img` and an A/B `.img`.**

### 7.2 Steps

1. **Golden image** (existing flow, unchanged):
   - Pi OS Lite 64-bit, plus Docker and meteorcli;
   - `meteorcli-prepare-image.sh` (`A/packaging/firstboot/meteorcli-prepare-image.sh`);
   - back it up with Meteor Imager.
   - Only change to `prepare-image.sh`: none needed. `/data` doesn't exist yet, and the expand marker is handled at first boot (§8).
2. **Convert:** `mender-convert --disk-image golden.img --config configs/raspberrypi4_64_config --config meteor_config --overlay overlay/`. Run in the mender-convert container at a pinned tag (**UNVERIFIED** current tag).
   - `MENDER_ARTIFACT_NAME=meteor-pios-<debian>-<version>`.
   - Data partition growth is left to MeteorCloud (§8), so mender-convert's own growfs is turned off (**UNVERIFIED** variable name).
   - Rootfs slot size is fixed (proposed 4 GiB; open question 3).
3. **Modify hook** (`meteor-ab-modify.sh`) runs on the extracted rootfs:
   - **Persistence:**
     - copy `/usr/local/bin/meteorcli` to the seed path `/usr/lib/meteorcli/meteorcli` (§4 row 1);
     - create the `/data` tree;
     - add the fstab bind lines;
     - add the `docker.service`, `containerd.service` and `NetworkManager.service` `RequiresMountsFor` drop-ins.
   - **System config:**
     - `sshd` HostKey drop-in;
     - journald drop-in;
     - watchdog drop-in;
     - pinned `daemon.json` (R3);
     - `/usr/lib/meteorcli/os-image.json` = `{"engine":"mender"}`.
   - **Mender:**
     - mask `mender-updated` and `mender-authd`;
     - install the `ArtifactInstall_Leave` state script for copy-at-install (§4 rows 10–11).
   - Whether mender-convert copies the input's `/data` into the data partition is **UNVERIFIED** (M0). If it doesn't, the hook stages the tree and the first boot creates it.
4. **Outputs:** `.img` (compressed) and `.mender`, plus `manifest.json`:
   - `artifact_name`, `device_type`;
   - mender-convert and client versions;
   - golden, `.img` and `.mender` SHA-256;
   - `dpkg-query` versions of docker/containerd/NetworkManager/mender/u-boot, used by R3/R4.
5. **Checks:**
   - R3/R4 diff against the previous release's manifest;
   - a lint that loop-mounts the `.img` rootfs and asserts the fstab lines, the seed binary, the masked units and `os-image.json`;
   - an SBOM of the rootfs (syft on the mounted rootfs, the same tool `images.yml` uses for SPDX).
6. **Upload** (script, via the existing API):
   - `.img` → artifact type `os_image`, `published=true`, metadata `{layout:"ab", os_engine:"mender", device_types}`;
   - `.mender` → `os_update`;
   - create the `os_image` release with `flash_image_artifact_id`.
   - Both files fit under the 8 GiB limit (`CP/app/core/config.py:329-332`).
7. **CI:** M1 ships a local script and docs only. Golden images are multi-GB and private. M5 adds a `workflow_dispatch` `os-image.yml` plus the QEMU persistence job (§10).

### 7.3 Boards

mender-convert 5.3.1 docs list `raspberrypi4_bookworm_64bit_config`, `raspberrypi4_trixie_64bit_config` and `raspberrypi5_trixie_64bit_config`. 32-bit Pi OS is not supported. Sources: [mender-convert README](https://github.com/mendersoftware/mender-convert), [Convert a Debian image](https://docs.mender.io/operating-system-updates-debian-family/convert-a-mender-debian-image).

- **Pi 4:** Bookworm or Trixie config. Confirmed on hardware only by M0.
- **Pi 5:** Trixie only. **So Trixie is the base that covers both boards** (open question 2). If it doesn't hold up in M0, see risk 2.
- **Kairos (later):** supports Pi 3 and Pi 4, 64-bit only. **No Pi 5**, because of U-Boot ([Kairos on Raspberry Pi](https://kairos.io/docs/installation/raspberry/)).

### 7.4 Trust chain: pick one

**Chosen: the existing org Ed25519 desired-software signature.**
- It already signs `artifact_sha256` and `spec` (`CP/app/deployments/software_service.py:33-45`; `A/internal/signing/verifier.go:136-145`).
- The agent verifies the whole `.mender` hash before handing it over, and the helper re-hashes it (§3.3).
- **Mender artifact signing is off** (no `ArtifactVerifyKey` in `mender.conf`).

Reasons:
- one key system with rotation already built (`docs/fleet/signed-updates.md:36-46`);
- a key baked into the rootfs could only be rotated by an OS release;
- we install only from a local, already-verified file, so Mender's per-payload signature adds nothing against network attackers.

The cost: whoever controls the control plane's org key can push an OS, the same trust as apps today but higher impact. Open question 6 offers an optional offline OS-signing key: `mender-artifact sign` in the pipeline, `ArtifactVerifyKey` in the image. It is compatible with this design and adds defence against a compromised control plane.

A side effect of this choice: no streaming install from a URL (`mender-update install <url>`). Our hash check needs the whole file, so `/data` must have room for one `.mender`.

---

## 8. Meteor Imager

- **Grow:** `GrowLinuxRoot` picks the type-83 MBR partition with the highest start in slots 1–4 (`IMG/internal/diskimage/grow.go:25-35`). On mender-convert's msdos layout (boot FAT, rootfs A, rootfs B, data) that is **data**, which is what we want: slots must stay a fixed size. The Linux path then resizes the filesystem (`IMG/internal/job/job.go:186-200`).
  - **UNVERIFIED:** that the layout uses 4 primary partitions with data as type 83. If mender-convert uses an extended partition, the Imager refuses (slots 1–4 only). M0 checks this.
- **First-boot grow on the device:** the Imager also writes `meteor-expand-rootfs` (`IMG/internal/flash/flash.go:202-221`). `meteorcli-settings.sh` would warn "root is not the last partition" and skip (`:499`).
  - Change: when `/usr/lib/meteorcli/os-image.json` exists, grow the **last** partition (data) with `sfdisk -N <n> ", +"` and `resize2fs`. This is the same code with a different target and is a no-op if the Imager already grew it.
- **First run:** the Imager writes to the `METEORCFG` FAT, else the first FAT partition (`IMG/internal/bootfs/volume.go:38-80`). That is the boot partition on a converted image. A/B images come from a prepared golden image (with `.meteor-settings`), so the Imager takes the *Meteor base image* path and writes only `.meteorenv` (`IMG/internal/bootfs/inject.go:99-109`): no `cmdline.txt` or cloud-init changes. This matters because with U-Boot in the chain, the firmware's `cmdline.txt` may not reach the kernel (**UNVERIFIED**).
  - **Open risk:** where the boot partition is mounted on a converted image, `/boot/firmware` or `/uboot` (**UNVERIFIED**). `meteorcli-settings.sh:79` searches `/boot/firmware /boot /boot/efi`. Add `/uboot` to that list, or label the boot FAT `METEORCFG` in the modify hook, which is searched first (`:66`).
- **Labelling:** the public `GET /api/v1/os-images` (`CP/app/artifacts/public_router.py`) returns `layout`, `os_engine` and `device_types` from artifact metadata. The meteor-imager repo shows an "A/B updates" badge and filters by board. That is a small change in the separate repo, not here.

---

## 9. Licensing

New rows in `docs/licensing.md` (main table `:9-39`; columns Component | Role | License | Production OK? | Meaning):

| Component | Role | License | Production OK? |
|---|---|---|---|
| Mender client (`mender-update`, `mender-auth`, `mender-flash`; C++) | On-device OS engine, A/B images only; daemons masked | Apache-2.0 | Yes, with obligations (license text and NOTICE in the image) |
| Mender client runtime libraries (Debian packages, e.g. libarchive, lmdb, OpenSSL 3, Boost, D-Bus/GLib) | Pulled in by the client packages | BSD-2 / OpenLDAP-2.8 / Apache-2.0 / BSL-1.0 / LGPL-2.1+ (**UNVERIFIED**; list exact packages from `dpkg` in M1) | Yes, with obligations |
| U-Boot (installed by mender-convert on Pi) | Bootloader, A/B switch | GPL-2.0-or-later | Yes, with obligations: **exact corresponding source** (with Mender patches) offered next to each `.img` |
| mender-convert, mender-artifact | Build-time tools, not shipped | Apache-2.0 | Yes |
| Kairos (future, not used) | Possible engine #2 | Apache-2.0 | Not used yet |

Notes for the page:
- No Mender server components are used (open source server AGPL-3.0 / enterprise commercial), and no commercial client add-ons (e.g. binary delta updates).
- `go-licenses` (`.github/workflows/supply-chain.yml:56-82`) doesn't see these. The image SBOM from §7.2 step 5 is the record, stored with each release.

`NOTICE.md`:
- add a Mender client paragraph;
- extend the device-image GPL source offer to name U-Boot and the exact mender-convert tag;
- the pipeline publishes `sources.txt` (tags/URLs) and, for U-Boot, a source tarball next to the `.img`.
- Check that `prepare-image.sh` keeps `/usr/share/doc/*/copyright`. Today it doesn't delete it.

Separate fix: create `.cursor/rules/third-party-licensing.mdc`, or repoint `AGENTS.md:78` and `docs/licensing.md:88`. Not part of this feature, but found while planning.

---

## 10. Testing

| Layer | What | Where |
|---|---|---|
| Unit (Go) | State machine: every transition and crash point, from a fake `Engine`; resume and Range handling; free-space check; commit gate (regressions only); target lock; interlocks with agent update | `A/internal/osupdate/*_test.go`, `A/internal/osengine/mender_test.go` (fake `mender-update` via an injected runner, as helper tools are run, `ops.go:106-130`) |
| Unit (Python) | `OsImageSpec` validation; `.mender` header parse (fixture built with `mender-artifact` in CI or a checked-in tiny artifact); skip reasons 1–9; rollout normalisation; cancel narrowing; adoption | `CP/tests/` |
| Contract | Schema additions; Go↔Python signed payload unchanged | existing `agent-contract` CI job |
| systemd container | `os.*` ops: allowlist, uid check, param validation (no caller paths, sha mismatch refused, symlink refused); transient unit created with the expected properties; `meteorcli-os-guard` arms and fires against a fake engine; `helper restore` re-creates a unit and a user; first boot installs the seed binary only when `/usr/local/bin/meteorcli` is missing | `A/test/systemd/run.sh` (fake `mender-update` at `/usr/bin` in the image) |
| QEMU persistence (M5, nightly + manual) | mender-convert `qemux86_64` from a Debian golden image with the **same** overlay/hook; boot A, enroll against a fake server, deploy an app; install `.mender` to B; reboot; run `meteorcli doctor --os-persistence` (all §4 rows) + gate; force a failure → rollback to A; apps intact | new `os-image.yml` job (KVM-enabled runner) |
| Pi 4 hardware | Full flow against the laptop lab (see `registry-143` lab notes): flash with Meteor Imager, enroll, app deploy, OS deploy, commit | manual checklist in `A/packaging/os-image/mender/README.md` |
| Power-cut matrix | Cut power at: mid-download, mid-install, after install before reboot, during reboot, during verifying, right after commit. Expect: resume / reinstall / continue / rollback-or-boot / guard rollback / committed | Pi 4, smart plug; results table in the README |
| Forced-rollback drill | Release whose image breaks something the gate checks (e.g. Docker masked). Upgrade A→B, gate fails, back on A, apps and identity intact, deploy shows `rolled_back`, budget pauses the rollout | Pi 4 + QEMU |
| Pi 5 spike | Same as Pi 4 smoke + one power cut; go/no-go | M0 |
| Filesystem protection (§15) | Root mounted read-only with the RAM overlay; a write to `/usr` or `/etc` is gone after a reboot; `mount -o remount,rw /` raises an alert; everything in §4 survives an OS swap **and** a plain reboot; app units and users are re-created by restore; `nosuid`/`nodev`/`noexec` options are in effect | QEMU + Pi 4 (M5) |

---

## 11. Milestones

| M | Scope | Acceptance criteria | Effort |
|---|---|---|---|
| **M0** Spike | Pi 4 + Pi 5: mender-convert on current Pi OS; standalone `install/commit/rollback` exit codes; U-Boot boot-count rollback; partition layout and types; boot partition mount point; `/data` copy behaviour; state scripts in standalone; U-Boot env location; **does the Pi OS initramfs (needed by overlayroot) still load under Mender's U-Boot** (§15) | Written results replacing every **UNVERIFIED** in §3.2, §3.6, §4, §7, §8; go/no-go per board | 1 wk |
| **M1** Persistence contract + image recipe | `packaging/os-image/mender/*`, `build-mender-ab.sh`, `manifest.json`, lint, SBOM; `/usr/local` bind + seed binary (no updater change); `helper restore` (units, users); `meteorcli-os-guard` unit (no-op without engine); settings.sh data grow + boot path; `doctor --os-persistence`; §4 rows 17–19; restore runs at **every** boot; `nosuid`/`nodev`/`noexec` mount options (§15 L1); licensing rows and NOTICE | An A/B `.img` flashed with Meteor Imager enrolls and runs apps on a Pi 4; a manual `mender-update install` + reboot + `commit` keeps identity, apps, Wi-Fi, users and SSH keys (doctor clean); agent self-update works on the A/B image; CI green incl. `run.sh` | 2.5–3 wk |
| **M2** Agent OS updater (flag `os_updates` in config, default off) | `osengine` (Mender), helper `os.*`, `osupdate` state machine, resumable download, commit gate, interlocks, `capabilities.os`, contract schema | With a hand-written signed desired item from a test server: Pi 4 goes A→B and commits; a broken image rolls back; power-cut matrix passes; unit + systemd tests | 3 wk |
| **M3** Control plane | `os_image` kind, `os_update` type, header parse, spec validation, skip reasons, rollout normalisation, cancel narrowing, Range on streamed download, semver gate, adoption (optional), remove Mender stub | A phased OS deploy from the API across 2 Pi 4s + 1 stock device: stock device skipped with a clear reason, canary commits, phase advances, forced failure pauses at threshold, deploy-level rollback reinstalls the old release | 2–2.5 wk |
| **M4** Console + docs | Release dialog, OS badge, deploy wizard warning + skip preview, device page OS card (engine, booted, slot, pending, phase); `docs/fleet/os-updates.md`, updates to `deployments.md:232-243`, `releases.md`, `architecture.md:160`, `contracts/device-agent-v1.md`; retire the old doc (§12) | An operator can build, upload, release, deploy and watch an OS update without the API; docs reviewed | 1.5 wk |
| **M5** Hardening | Maintenance windows; helper verifies signature itself; QEMU persistence CI + `os-image.yml`; optional offline OS-signing key; artifact cleanup; **read-only root with RAM overlay, `root_mode` reporting + alert rule, no apt/root SSH on images (§15 L2)**; remove flag | QEMU job green nightly; window deploy on hardware; filesystem protection tests (§10) pass; flag removed | 3–4 wk |

What happens to the old doc (M4): replace `docs/future/mender-friendly-os-ab.md` with a 5-line stub ("Superseded by [OS engines](os-engines-plan.md); no Mender server is used"). Then delete it once `docs/fleet/os-updates.md` ships. Update `docs/future-plans.md:8`.

---

## 12. Risks (ranked)

1. **Pi OS + mender-convert + U-Boot on Pi 4 doesn't work well enough** (kernel/firmware placement, boot counter, Bookworm/Trixie support). *Would change:* engine #1 becomes Pi `tryboot` A/B (e.g. RAUC) behind the same interface. Found in M0, before M1 spends effort.
2. **Pi 5.** mender-convert has a Pi 5 config only for Trixie, and Kairos has no Pi 5 support at all. *Would change:* if Mender on Trixie fails on Pi 5 in M0, Pi 5 gets an engine built on the Pi firmware's own `tryboot` A/B, behind the same interface. Kairos can never be the Pi 5 answer.
3. **Persistence gaps** (a file the contract missed) → a device loses identity or apps after a swap. *Mitigation:* the doctor check is part of the commit gate. A device that fails it rolls back instead of committing; QEMU and hardware drills too.
4. **The boot partition is not updated by rootfs artifacts.** Kernel/DTB live in the rootfs slot under Mender's Pi integration (**UNVERIFIED**), but firmware files and `config.txt` on the boot FAT never change. A new kernel needing newer firmware breaks boot, and the boot counter would roll it back. *Would change:* a separate, rare "boot partition" update path; out of scope now.
5. **Docker/containerd data written by a newer OS breaks after rollback.** *Mitigation:* R3 pinning + pipeline diff + drill.
6. **Bandwidth:** full-rootfs updates of about 0.5–1.5 GB compressed (**UNVERIFIED**). Mender binary delta is commercial. *Would change for cellular fleets:* smaller rootfs, stronger compression, or Kairos OCI layers.
7. **Health gate tuned wrong:** too strict → mass rollbacks; too loose → bad OS committed. *Mitigation:* regressions-only app check, canary phase, failure budget.
8. **Card size:** 2 × slot + data on 8 GB cards is tight. Minimum card size goes into the docs (open question 3).
9. **Control-plane compromise → fleet OS push.** *Mitigation:* optional offline OS key (M5).
10. **Cancel semantics** surprise operators (devices keep going). *Mitigation:* the API response and console list them explicitly.
11. **Read-only root breaks something that writes to the OS partition** (a package, a forgotten path). *Mitigation:* the image lint + QEMU test check that no unit fails with a read-only root; anything that needs to keep data goes into §4, everything else lives in the RAM layer. *Would change:* if overlayroot can't run under Mender's U-Boot (M0), use the fallback in §15 L2.

## 13. Open questions for you

1. **OS release naming:** is `meteor-pios-<debian>-<YYYY.MM.patch>` OK as `artifact_name`?
2. **Base OS:** Trixie is recommended, because mender-convert's Pi 5 config is Trixie-only (§7.3). OK?
3. **Slot size and minimum card:** 4 GiB per rootfs slot, 16 GB minimum card?
4. **Defaults:** commit timeout 10 min, device timeout 2 h, failure threshold 10%, canary of 1 device. OK?
5. **Adopt the flashed OS** as the installed release (§6.5), so the first OS deploy can be rolled back by the deploy action?
6. **Offline OS-signing key** (Mender artifact signing on top of Ed25519) in M5, or never?
7. **Delete the Mender provider stub and `DEPLOYMENT_PROVIDER=mender` now** (M3), as proposed?
8. **Maintenance windows:** needed in the first usable version (move to M3), or M5 is fine?
9. **Golden image storage:** where should golden images live for the pipeline and a future CI job?
10. **Users made with `users.add`** survive OS updates by design (§4 row 6). Confirm that's wanted rather than "image users only".
11. **Filesystem protection level:** L1 + L2 (§15) by default on every A/B image, with L3 only on request? And should a device whose root is writable be **blocked from OS deploys**, or only flagged?

---

## 14. Change map: Mender now, Kairos later

### 14.1 Where the engines differ

| | Mender (now) | Kairos (later) |
|---|---|---|
| Source | `.mender` file, artifact type `os_update`, downloaded to `/data` | OCI image in MeteorCloud's registry, pinned by digest; `kairos-agent` pulls it |
| Integrity | signed `artifact_sha256`; the helper re-hashes the file | signed `image_digest` in the spec |
| Install | `mender-update install <file>` | `kairos-agent upgrade --source oci:…@sha256:…` |
| Commit | `mender-update commit` after the gate | none (automatic) → `ErrAutoCommit` |
| Rollback | permanent (`rollback` + reboot, or the boot counter) | lasts one boot (`bootentry --select fallback`) → re-pin with the previous digest |
| Persistent storage | `/data` + fstab binds in the image | `/usr/local` + `CUSTOM_BIND_MOUNTS` in an `/oem` cloud-config; `/etc` and `/var` reset **every boot** |
| Pi boards | 4 (Bookworm/Trixie), 5 (Trixie) | 3/4 only |
| Image build | golden Pi OS → mender-convert | Dockerfile `FROM quay.io/kairos/<distro>` → registry push → AuroraBoot raw image |
| Meteor Imager | grows `data` (fine), `.meteorenv` on boot FAT | Kairos creates its own partitions on first boot → the Imager must **not** grow; first-boot config goes in COS_OEM (not FAT: **gap**) |

### 14.2 Agent: shared by both engines (`A/`)

| File | Change |
|---|---|
| `internal/osengine/engine.go` (new) | `Engine`, `Caps{ExplicitCommit, PersistentRollback, Sources}`, `State`, `Source{File, SHA256, OCIRef, Cred}`, `Detect()` reading `/usr/lib/meteorcli/os-image.json` + `os-release.json`; a name→adapter map like `internal/deploy/runtimes.go` `kinds` |
| `internal/osengine/none.go` (new) | stock devices: no engine |
| `internal/osupdate/{manager,state,gate,guard}.go` (new) | state machine §3.4 (+ `repinning`), commit gate §3.5, guard §3.6, interlocks |
| `internal/deploy/reconcile.go:58-64` | route `kind == "os_image"` to `osupdate.Manager` before the runtime lookup (today it reports "Unsupported release kind"). While the manager is busy, app items are reported `pending`. `stale()` (`:113-119`) also protects `os` |
| `internal/deploy/runtimes.go:47-52` | `Kinds()` adds `os_image` only when an engine is detected and the `os_updates` flag is on |
| `internal/deploy/artifacts.go:27-92` | resumable mode: stable `.partial` name, Range resume, free-space check, no total timeout (Mender only) |
| `internal/api/download.go:20-95` | send `Range`, handle `206`, per-call timeouts |
| `internal/api/routes.go:82-95` | `Capabilities.OS *OSCapabilities` |
| `internal/heartbeat/heartbeat.go:159-172` | fill `OS` from the manager's cache |
| `internal/deploy/reports.go` | optional `phase` field |
| `internal/helper/ops.go:198-246` | add `os.state`, `os.install`, `os.commit`, `os.rollback` |
| `internal/helper/os.go` (new) | op bodies; transient-unit launcher shared with `update.go:63-87` (move into `transient.go`); file re-hash (Mender); private one-command `DOCKER_CONFIG` for the registry credential (Kairos), the same pattern as `internal/helper/pull.go` |
| `internal/helper/systemd.go:68-167`, `users.go:185-269` | record installed units and users under `StateDir` for restore |
| `internal/helper/restore.go` (new) + `internal/cli/helper.go` | `meteorcli helper restore` (units, users, sudoers rules) at **every** boot (needed on Kairos, where `/etc` resets) |
| `internal/cli/commands.go:62-76`, `internal/cli/os.go` (new) | `meteorcli os status`, `os guard [--expire]` |
| `internal/actions/update.go:28-101` | refuse `update_agent` while an OS phase is active |
| `internal/doctor/doctor.go` | `--os-persistence` check (also used by the gate) |
| `internal/config/paths.go`, `config.go:13-51` | `OSEngineFile`, `OSReleaseFile`; `os_updates` flag |
| `internal/update/*`, `internal/helper/update.go`, `install.sh` | **no change** (`/usr/local` is persistent on both engines, §4) |
| `packaging/meteorcli-os-guard.service`, `meteorcli-helper-restore.service` (new) | installed by `install.sh:110-118` on every device; exit at once without an engine |
| `packaging/firstboot/meteorcli-settings.sh:79,468-514` + `.service` | seed copy of the binary; grow the last partition when an engine exists (Mender only); add `/uboot` to the search; `RequiresMountsFor=/usr/local /etc/meteorcli /var/lib/meteorcli` |
| `test/systemd/run.sh`, `Dockerfile` | fake `mender-update` (later a fake `kairos-agent`); op validation, guard, restore |

### 14.3 Agent: Mender only

- `internal/osengine/mender/mender.go` (new): the command table in §3.2.
- Transient unit properties for `os.*`: §3.3.

### 14.4 Image: Mender only (new `A/packaging/os-image/mender/`)

- `meteor_config`: mender-convert config with `USER_LOCAL_MODIFY_HOOK`, `MENDER_ARTIFACT_COMPRESSION`, slot size.
- `meteor-ab-modify.sh`: fstab binds (`/usr/local`, `/etc/meteorcli`, `/var/lib/meteorcli`, `/var/lib/meteorcli-helper`, `/var/lib/docker`, `/var/lib/containerd`, NM connections, `/home`, journal), seed binary, `os-image.json` and `os-release.json`.
- `overlay/`:
  - `etc/mender/scripts/ArtifactInstall_Leave_50_meteor-persist` (machine-id, hostname, hosts into the inactive slot);
  - mask links for `mender-updated` (+ `mender-authd` if installed);
  - drop-ins: docker/containerd/NetworkManager `RequiresMountsFor`, sshd HostKey, journald, watchdog;
  - pinned `etc/docker/daemon.json`.
- `scripts/os-image/build-mender-ab.sh` (new): convert, manifest, R3/R4 diff, lint, SBOM, upload.

### 14.5 Kairos only (later; no code now)

- `internal/osengine/kairos/kairos.go`:
  - `Install` = upgrade with an OCI ref plus a temp `DOCKER_CONFIG`;
  - `Commit` = `ErrAutoCommit`;
  - `Rollback` = `bootentry --select fallback` + reboot, then re-pin;
  - `State` from `/etc/os-release` `KAIROS_*` + `os-release.json`.
- `A/packaging/os-image/kairos/Dockerfile`: `FROM quay.io/kairos/<debian|ubuntu>`, plus Docker, seed binary, units, `os-image.json`.
- `oem/90_meteor.yaml`: `CUSTOM_BIND_MOUNTS` for `/etc/meteorcli /var/lib/meteorcli /var/lib/meteorcli-helper /var/lib/docker /etc/NetworkManager/system-connections`. `/etc/ssh`, `/etc/systemd`, `/home`, `/var/log` and `/var/lib/containerd` are already persistent by default.
- `scripts/os-image/build-kairos.sh`: `docker build` → `meteorcli push` (#155) → AuroraBoot raw `.img` for Pi 4 → upload.
- **Gaps to solve before Kairos:**
  - first-boot enrollment config from Meteor Imager (it writes FAT only; Kairos reads COS_OEM);
  - Imager must skip grow for `layout: "kairos"`;
  - the transient-unit paths `kairos-agent` needs;
  - machine-id persistence.
  All **UNVERIFIED**.

### 14.6 Control plane (`CP/`)

| File | Change |
|---|---|
| `app/releases/kinds.py:16-27,163-248` | `OS_IMAGE` kind; `OsImageSpec` (§1.2, plus `registry`/`image`/`image_digest` for Kairos, the same keys as `DockerSpec:83-90`); a `validate_artifact_for_kind` branch (Mender → `os_update` artifact required; Kairos → registry image, no artifact); `workload_key_from_spec` → `"os"`; reject `"os"` as a container or project name |
| `app/artifacts/models.py:37-44` | `ArtifactType.OS_UPDATE` (no migration: non-native enum) |
| `app/artifacts/mender_header.py` (new), `service.py:223-266` | parse the `.mender` header into `metadata.mender` after upload |
| `app/releases/service.py:53-61` | Kairos: reuse `RegistryImages.pin` (digest pinning); Mender: check against the header |
| `app/registry/images.py:59-65,208-222` | **no change**: the same spec keys make `registry_images()` and `issue_pull_token()` work for workload `os`. `catalog.py:199` already protects pinned digests from garbage collection |
| `app/deployments/service.py:71-73,189-222,417-485` | label; `os_image_skip_reason` (§2.3, strict); rollout normalisation |
| `app/deployments/rollout.py:222-237,381-397`, `schemas.py:45-95` | `os_image` always phased; timeout on every strategy |
| `app/adapters/native_deployment.py:88-160` | cancel narrowing by `phase` |
| `app/deployments/software_schemas.py:75-95`, `software_service.py:295-420` | store `phase` (in the software detail JSON, `0002_software_detail`); adopt the flashed OS (§6.5; required for Kairos) |
| `app/devices/capabilities.py:67-87` | normalise `capabilities.os` |
| `app/core/semver.py` (new) | `min_agent_version` comparison (rules from `A/internal/update/version.go:16-48`) |
| `app/artifacts/router.py:186-201`, `app/ports/storage.py:31-54`, `adapters/s3_storage.py`, `adapters/filesystem_storage.py`, `app/devices/agent_router.py:175-210` | Range / `206` |
| `app/artifacts/public_router.py` | expose `layout`, `os_engine`, `device_types` |
| delete `app/adapters/mender_deployment.py`; `adapters/__init__.py:96-115`; `core/config.py:219-222` | drop the Mender server stub |
| `alembic/` | none expected |

### 14.7 Contracts, console, docs

- **Contracts** (`contracts/schemas/agent/common.json:183-191,277-349,384-438`, `device-agent-v1.md:62-90`):
  - `os_image` kind, `capabilities.os`, report `phase`;
  - tests in `CP/tests/test_agent_contract_schemas.py` and the Go contract job.
- **Console:**
  - `api/fleet/types.ts:36,38` (types);
  - `components/releases/CreateReleaseDialog.tsx`, `releaseArtifacts.ts` (OS form: Mender = artifact, Kairos = registry image, greyed out);
  - `pages/releases/ReleasesPage.tsx` (badge);
  - `components/deployments/DeployWizard.tsx` (reboot warning, default phases, skip preview);
  - `pages/deployments/DeploymentDetailPage.tsx` (phase);
  - new `components/fleet/DeviceOSPanel.tsx` on `pages/fleet/DeviceDetailPage`, keeping `os` out of `DeviceSoftwarePanel.tsx`;
  - `pages/artifacts` (`os_update` label, header info).
- **Docs:**
  - new `docs/fleet/os-updates.md`;
  - `docs/fleet/deployments.md:232-243`, `releases.md`, `signed-updates.md`, `rollback.md`;
  - `docs/architecture.md:160`, `licensing.md`, `NOTICE.md`;
  - `docs/future-plans.md:8`; stub for `mender-friendly-os-ab.md`;
  - `A/packaging/firstboot/README.md`, `AGENTS.md:48`.

### 14.8 Build order

1. Engine-neutral agent pieces: `osengine` + `none`, persistence and restore, guard, contracts.
2. Mender adapter + image recipe (M1–M2).
3. Control plane + console (M3–M4).

Kairos later adds only §14.5 plus the four gaps listed there.

---

## 15. Filesystem protection on Mender images

Kairos has a read-only, throw-away OS built in. On Mender, the image has to set this up. Most of the work is already done by §4, which lists every path that must stay writable and moves it to `/data`. This section adds the rest.

### 15.1 What the plan already protects

- **Tampering doesn't survive an update.** Every update rewrites the whole inactive slot.
- **The update path is signed.** The org Ed25519 signature covers the image hash, and the helper re-hashes the file before running the engine (§3.3, §7.4).
- **The agent process can't write the OS directly.** It runs as `meteor` with `ProtectSystem=strict` and writes only `/var/lib/meteorcli /run/meteorcli` (`A/packaging/meteorcli.service:36,41`). The root helper runs only allowlisted operations for the meteor uid (`A/internal/helper/ops.go:198-246`). This is not a boundary against whoever controls the `meteor` account: some allowlisted operations are broad (`systemd.install_unit` checks a unit's shape, not its `ExecStart`), so control of that account can run commands as root through the helper, and with them change the OS.

**What's still missing:** between updates, anyone with root on the device can change the running OS, and those changes stay until the next update.

### 15.2 Levels

| Level | What | Milestone | Cost |
|---|---|---|---|
| **L1** Mount options | `nosuid,nodev` on every `/data` mount; also `noexec` on `/home` and the journal. Not on `/usr/local`, `/var/lib/docker` or `/var/lib/containerd`, which must run programs | M1 | Low |
| **L2** Read-only, throw-away root (recommended default) | OS partition mounted read-only, with a RAM overlay on top (overlayroot) | M5 | Medium |
| **L3** Provable integrity | Pi secure boot + dm-verity on the OS partition; encrypted `/data` | On request | High |

### 15.3 L2 design: same model as Kairos

1. **The OS partition is mounted read-only.** Mender writes the *inactive* slot directly to the disk and never needs the running root to be writable.
2. **A RAM layer sits on top** (overlayroot, the feature behind raspi-config's "Overlay file system", built into the initramfs). Writes to `/etc`, `/var` and the rest succeed but disappear at reboot.
3. **Persistent paths come from `/data`** through the §4 bind mounts, made after the overlay is in place. They behave exactly as without L2.
4. **`meteorcli helper restore` runs at every boot** (§4 rows 5–6). It re-creates app systemd units, users and sudoers rules in the RAM layer. Because the image's `/etc` always comes first after a reboot, a new OS release's config is never hidden by stale files; only what MeteorCloud manages is re-applied. Kairos needs this restore anyway, since its `/etc` resets every boot (§3.9).
5. **The helper keeps writing where it writes today** (`/etc/systemd/system`, `/etc/sudoers.d`, `/etc/passwd`, NetworkManager profiles; `A/internal/helper/ops.go:94-95`). With L2 those writes land in the RAM layer, and restore or the `/data` binds make them last. **No helper code change** apart from restore.

**Why not a plain read-only root without the RAM layer:** every helper write into `/etc` would fail, and so would many Debian services that write under `/var`.

**Fallback, if overlayroot's initramfs can't run under Mender's U-Boot (M0 check):** mount the OS partition read-only from `/etc/fstab`, put tmpfs on `/var/tmp`, `/var/cache` and the like (§4 row 19), and mount a RAM overlay on `/etc` from an early unit. That is weaker than L2: units in `/etc/systemd` are read before the overlay exists, so it needs a `daemon-reload` after.

### 15.4 Changes

| File | Change |
|---|---|
| `A/packaging/os-image/mender/meteor-ab-modify.sh` | install `overlayroot` (or its Pi OS equivalent) and enable it on the OS partition; fstab options for L1; binds for §4 rows 17–18; tmpfs entries for row 19; mask `apt-daily*.timer`; `PermitRootLogin no` in an sshd drop-in |
| image lint (§7.2 step 5) | assert the overlay is configured, fstab options are correct, and nothing in the image needs a writable root (boot the image in QEMU and check `systemctl --failed` is empty) |
| `A/internal/platform/platform.go` | new `RootMode()`: `ro-overlay`, `ro` or `rw`, read from `/proc/mounts` |
| `A/internal/api/routes.go:82-95`, `contracts/schemas/agent/common.json:384-438` | `capabilities.os.root_mode` |
| `A/internal/doctor/doctor.go` | warn when an A/B device reports `rw` |
| `CP/app/rules/` (alert rules) | built-in rule "A/B device root is writable" |
| `CP/app/deployments/service.py` (§2.3) | optional skip reason "Root is writable" (open question 11) |
| console `components/fleet/DeviceOSPanel.tsx` | show root mode with a warning badge |
| `A/packaging/os-image/mender/README.md`, `docs/fleet/os-updates.md` | how to debug a device with L2 (`overlayroot-chroot`, or a temporary writable boot), and why `apt install` on a device is lost |

### 15.5 L3 (only if a customer needs it)

- **Secure boot:** the Pi 4 and Pi 5 can boot only signed images, but enabling it burns a customer key into one-time-programmable memory, which can't be undone. U-Boot and the kernel must then be signed too.
- **dm-verity:** the OS partition is checked against a hash tree built into the image, so any change is detected on read. mender-convert doesn't build this for you (**UNVERIFIED**); it would mean a custom step that adds the hash tree to each slot image and its root hash to the boot chain. Kairos only reaches the same level with Trusted Boot.
- **Encrypted `/data`:** LUKS with a key derived from the Pi's private key in one-time-programmable memory. It protects a stolen SD card and does nothing against an attacker on a running device.
- Each item gets its own plan and hardware spike before any work.

### 15.6 Kairos (later)

L2 is Kairos's default: read-only OS, `/etc` and `/var` reset at every boot. L1 options go into the same `/oem` cloud-config as `CUSTOM_BIND_MOUNTS` (§14.5). L3 corresponds to Kairos Trusted Boot, which is not available on the Pi.
