# Deployments

A **Deploy** sends an [artifact](artifacts.md) version to selected devices (or groups /
types). Containers, stacks and OS updates can be deployed; the artifact's install
**spec** is the default, and a Deploy can change settings such as ports or env for this
rollout with **overrides** (never the image or file itself: that is a new artifact
version). MeteorCloud always records the Deploy (history + per-device progress). Who
**executes** it is selected with `DEPLOYMENT_PROVIDER`.

The settings devices install with (the artifact's spec plus the overrides) are stored on
the Deploy when it is created (`spec` in the response) and never change afterwards. A
rollback goes back to the previous Deploy, with its version, settings and secrets.

With the default **native** provider, MeteorCloud writes **desired** software on
each target and agents apply it (`docker`, `docker_compose`, and
`os_update` for A/B OS updates — see [installing on devices](artifacts.md#installing-on-devices) and
[OS updates](os-updates.md)). Optional MQTT `sync_desired` wakes them to poll sooner.
Desired software is signed per organization and verified on the device ([Signed updates](signed-updates.md)).
Devices that reported they lack the runtime for the kind (e.g.
`capabilities.docker: false`) are marked **skipped**, and so are devices that
[already run this version with these settings](#already-installed-devices). Rollout may be
`immediate`, `batched` (`batch_size`, optional `delay_seconds`) or `phased`
(canary and percentage phases with a soak time and a failure budget, see
[Rollout strategies](#rollout-strategies)). Use **Retry failed**,
**Rollback** and [**Uninstall**](#uninstall) on the Deploy detail page when needed. OS updates
go through the same native provider: the Mender (standalone) or Kairos client on the device
does the A/B swap; there is no Mender server.

Agents download file artifacts with their device token
(`GET /api/v1/agent/artifacts/{id}/download`) only when that artifact is on the
device’s current desired software. The agent verifies `X-Checksum-SHA256`.

## Deploy software to a device

1. The software must be an [artifact](artifacts.md) first: an app (one or several containers), under **Software → Artifacts**.
2. Click **Deploy** on the artifact version, or open **Deployments → Deploy** and choose it.
3. **Settings**: ports, environment values and secrets. The artifact's defaults are filled in. Docker and Compose apps get SDK credentials automatically (`METEORCLOUD_*` and a token file). Stream limits are set [with the API](../data-plane/applications.md#permissions).
4. **Targets**: devices or groups. For a group, **Add to the group's apps** keeps the app on the
   [group's list](device-types.md#apps-of-a-group), so devices that join later show it.
5. **Review** shows what each device will do. Choose **Immediate**, **Batched** or **Phased**
   ([Rollout strategies](#rollout-strategies)), then click **Deploy**.

The Deploy's page shows the progress of every device ([After you deploy](#after-you-deploy)).

## API

Requires `deployment.read` to list and view. Creating requires `deployment.create`.
Cancel and pause require `deployment.cancel`; resume requires `deployment.create`.
Device-group scoped operators can only target devices in their groups.

| Method | Path | Notes |
|--------|------|-------|
| `GET` | `/api/v1/organizations/{org}/deployments` | Filters: `status`, `artifact_id`, `page`, `page_size` |
| `POST` | `/api/v1/organizations/{org}/deployments` | Start a Deploy |
| `POST` | `/api/v1/organizations/{org}/deployments/preview` | Same body; returns the settings devices would get and, per device, `install` or `skip` with the reason and what it runs now. Writes nothing; refusals are the same errors as a create (`deployment.create`) |
| `GET` | `/api/v1/organizations/{org}/deployments/{id}` | Detail + per-device rows |
| `POST` | `/api/v1/organizations/{org}/deployments/{id}/cancel` | Cancel an in-progress or paused Deploy |
| `POST` | `/api/v1/organizations/{org}/deployments/{id}/pause` | Stop activating new devices (batched/phased, in-progress only; `409` otherwise) |
| `POST` | `/api/v1/organizations/{org}/deployments/{id}/resume` | Resume a paused Deploy and tick it at once (`409` unless paused) |
| `POST` | `/api/v1/organizations/{org}/deployments/{id}/retry-failed` | Re-queue failed devices (`deployment.create`) |
| `GET` | `/api/v1/organizations/{org}/deployments/{id}/rollback-preview` | Where a rollback would send each device (groups by previous Deploy, skipped devices) and `blocked_code` / `blocked_reason` when it cannot run now |
| `POST` | `/api/v1/organizations/{org}/deployments/{id}/rollback` | Returns `{ deployments, skipped, failed }`: one new Deploy per previous Deploy the devices ran (`deployment.rollback`) |
| `GET` | `/api/v1/organizations/{org}/deployments/{id}/uninstall-preview` | Which devices an uninstall would act on (`devices`), which are left alone and why (`skipped`), and `blocked_code` / `blocked_reason` |
| `POST` | `/api/v1/organizations/{org}/deployments/{id}/uninstall` | Body `{ "delete_data": false, "device_ids": [...] }` (`device_ids` optional: the preview's devices; `409 uninstall_devices_changed` if another device runs it now). `202 { devices, skipped }`: the devices that got an uninstall order (`deployment.uninstall`, owners and admins) |

### Create body

```json
{
  "artifact_id": "<uuid>",
  "name": "optional label",
  "overrides": { "ports": ["8080:80"], "env": { "LOG_LEVEL": "info" } },
  "secrets": { "API_TOKEN": "…" },
  "target": {
    "device_ids": ["<device-uuid>"],
    "group_ids": [],
    "device_type_ids": []
  },
  "rollout": { "strategy": "immediate" },
  "endpoint": {
    "hostname": "shop-k7m2x.meteor-edge.com",
    "port": 80
  }
}
```

`overrides` (optional) is merged over the artifact's spec, key by key. `image`,
`image_digest`, `registry` and `registry_images` come from the artifact and are refused
(`422 override_not_allowed`); so is `secret_env`. A docker artifact without a
`container_name` (or a Compose one without a `project_name`) gets the last part of the
artifact's name (`team/web` runs as `web`). The result is checked against the kind
(`422 invalid_deploy_spec`). `secrets` (single containers and stacks) are environment values
stored encrypted for this Deploy and fetched by the device when it starts the container or
stack; a stack's `secret_env` names are required (`422 secrets_missing` names the ones not
given), and a device whose agent does not list `compose_secrets` is skipped for it;
they are never returned (`secret_names` lists the names). `secrets_from_deployment_id` reuses
the values stored with an earlier Deploy (for "deploy again"); `secrets` add to or replace them, and `drop_secrets` names the ones to leave out.

Responses also carry `rolled_back` (a rollback was made from this Deploy, so resume and retry
are refused) and `has_previous` (a device that received it has an earlier working Deploy, so a
rollback has somewhere to go; false for a first install, where the console shows no **Rollback**
and, if the install failed, points at **Uninstall**).

The artifact version must be a workload kind (`422 artifact_not_deployable` for OS images,
firmware and the like). Registry images are pinned by digest, so every device gets the
same bytes even if the tag moves.

`endpoint` is optional. It publishes the app on every device that installs it (or already
runs it), one address per device. For one device `hostname` is that address. For several
devices (or groups) it is a pattern with `{public_id}`, the public ID of each device
(`shop-{public_id}.meteor-edge.com` → `shop-k7m2x.meteor-edge.com`), or leave it out: a device keeps
the address the app already has, else gets `<app>-<public ID>`. A fixed name for several devices is refused
(`422 endpoint_hostname_not_unique`). `POST .../deployments/preview` with the same `endpoint`
returns each device's address in `devices[].public_hostname`. Each app/port needs its own
hostname (80 and 8080 on the same device are two endpoints). The public URL stays `unknown`
until that workload is healthy. See [Endpoints](endpoints.md).

Batched example: `"rollout": { "strategy": "batched", "batch_size": 2 }`.
Devices beyond the batch stay **queued** until the current batch is terminal.
Phased example: see [Phased body](#phased-body).

At least one of `device_ids`, `group_ids`, or `device_type_ids` is required.

A Deploy goes to the devices a group has now. It also puts the app on the group's
[list of apps](device-types.md#apps-of-a-group), so a device that joins later shows it as missing;
`"save_to_groups": false` leaves the list alone.
Disabled devices are skipped, and so are devices whose type the artifact is not for
([device types](artifacts.md)); when that is all of them the answer is `422 device_type_mismatch`.
A rollback does not check the types. Empty expansion after filters returns `422`.

Responses include `provider` (e.g. `native`) and optional `provider_ref` (vendor id).

### Already installed devices

A Deploy skips a device that already runs this artifact version with the same
settings, so an up-to-date device does not restart. It is skipped when its last
report shows the current Deploy for that workload installed, in sync and healthy,
and that Deploy installed the same artifact version with the same spec. The row is marked **skipped** with the reason, and
a Deploy where every device is skipped completes straight away.

Other devices install as usual. That includes unhealthy, failed or still
installing devices, another version, and the same version with other settings
(a file artifact is not downloaded again if the device still has it).

To reinstall anyway, for example to repair a device, send `"force": true` or tick
**Reinstall where already installed** in the Deploy wizard. Skipped devices do not
count towards rollout waves or the failure budget, and Rollback leaves them alone.

With `endpoint`, an already installed app is published without a reinstall.

### Cancel

Works on in-progress and paused Deploys. Pending, updating, queued and timed-out
devices are marked cancelled. With the native provider, desired software on
activated devices (pending, updating, timed out) is restored to the previous
Deploy when one was recorded; otherwise desired is cleared. A device whose
desired software a newer Deploy has since written is left alone, even when that
Deploy installs the same version (each Deploy records the `desired_revision` it
wrote). Queued devices
never received the new version and keep what they had. Devices that already succeeded stay
as they are.

## Rollout strategies

### Which one to use

| Fleet size | Suggested rollout |
|------------|-------------------|
| 1–10 devices | `immediate`, or `phased` with a canary of 1 (`Canary 1, then all`) |
| 10–100 devices | `phased` `1 / 10% / 100%` |
| 100+ devices | `phased` with `max_concurrent` and `failure_threshold_percent` |

`batched` remains for fixed-size waves without a failure budget.

### Phased body

```json
{
  "strategy": "phased",
  "phases": [
    { "count": 1 },
    { "percent": 10, "delay_seconds": 3600 },
    { "percent": 100, "delay_seconds": 86400 }
  ],
  "max_concurrent": 50,
  "failure_threshold_percent": 10,
  "pending_timeout_seconds": 86400
}
```

| Field | Limits | Meaning |
|-------|--------|---------|
| `phases` | 1–10 items, required | Cumulative share of the deployable (non-skipped) targets at the end of each phase |
| `phases[].count` | ≥ 1 | Absolute device count. Exactly one of `count` / `percent` per phase |
| `phases[].percent` | 1–100 | Share of deployable targets, rounded up, at least 1. The last phase must be `percent: 100` |
| `phases[].delay_seconds` | 0–604800 (7 days), not on phase 1 | Soak time, counted from when the previous phase became terminal |
| `max_concurrent` | 1–10000, default none | At most this many devices pending or updating at once within a phase |
| `failure_threshold_percent` | 0–100, default none | Pause when the failure rate reaches this value (`0` pauses on the first failure) |
| `pending_timeout_seconds` | 60–2592000 (30 days), default none | Mark a device `timed_out` when it stays pending this long after activation |

Sizes must be strictly increasing among `count` phases and among `percent`
phases. `batch_size` and `delay_seconds` are rejected for `phased`; the phased
fields are rejected for `immediate` and `batched`.

### How phases advance

Each device is **queued** until the rollout activates it: desired software is
written, the row becomes **pending** and `activated_at` is set. Within a phase
the most recently seen devices (`last_seen_at`) go first; batched keeps target
order.

The next phase starts when:

1. every activated device is terminal (`succeeded`, `failed`, `timed_out` or
   `cancelled`),
2. the next phase's `delay_seconds` has passed since that moment, and
3. the failure rate is below `failure_threshold_percent`.

Phase sizes are computed from the real fleet size. A phase that adds no
devices (for example 10% of 7 devices is still 1, the same as the canary) is
skipped together with its delay. With `max_concurrent`, a phase fills up as
earlier devices finish.

**Failure rate** is `failed / (succeeded + failed)` over all activated devices.
It uses current health: a device that installed and later reports
**unhealthy** (stopped or crashing) counts as failed, even if its install row
still says succeeded. For phased Deploys, an install that reports in-sync but
unhealthy is recorded as **failed**. Skipped, cancelled and timed-out devices
are not counted. The rate is checked on every tick, so a phase can pause half
way. Once every device is activated there is nothing left to hold back, so the
threshold no longer pauses the Deploy.

Rollouts advance on every heartbeat from a device in the Deploy and on a
background sweep every `DEPLOY_TICK_INTERVAL_SECONDS` (default `60`; `0`
disables the sweep, then only heartbeats advance rollouts). Each tick takes a
row lock on the Deploy, so several API replicas never activate the same phase
twice. One replica sweeps at a time (a Postgres advisory lock), and each Deploy
is committed on its own, so a heartbeat waits for at most one Deploy's tick.

The Deploy detail page shows **Phase N of M** and the soak time left before
the next phase.

### Offline devices

An activated device that is offline stays **pending** (the console shows
**Waiting for device** until it checks in). With `pending_timeout_seconds`
set, it becomes **timed_out** that long after activation, which counts as
terminal so the phase can move on, and is excluded from the failure rate.
Desired software is left in place: when the device comes back it still
installs the version, and its row moves to succeeded or failed. A late report
never reopens a Deploy that already finished. A Deploy whose devices all
timed out (or failed) ends as **failed**.

### Pause, resume, cancel, rollback

- **Pause** (`deployment.cancel`) stops new activations on an in-progress
  batched or phased Deploy. Activated devices keep installing and reporting.
  `rollout.state.paused_reason` is `manual`, or `failure_threshold` when the
  failure budget paused it; `paused_at` records when.
- **Resume** (`deployment.create`) clears the pause and ticks at once. The
  failure rate is checked again, so a Deploy paused by the threshold pauses
  again unless the rate dropped: use **Retry failed** first (it keeps the
  Deploy paused), or cancel / roll back.
- **Cancel** works while paused (see [Cancel](#cancel)).
- Devices can also roll back on their own when the spec has a `health_check`
  ([automatic rollback](rollback.md)). Such a device counts as failed here.
- **Rollback** works on paused and finished Deploys and only targets devices
  that were activated (received the new version). Queued devices are left alone.
  Once a Deploy is rolled back, **Resume** and **Retry failed** on it return
  `409 deployment_rolled_back`, so they cannot write the version again.
- Rollback is per **workload** (container `container_name`,
  Compose `project_name`): rolling back a Compose Deploy only touches that
  Compose app, never another app on the same device.
- Each device goes back to **its own** last working Deploy before this one
  (following `previous_deployment_id` on its rows): the same artifact version,
  settings and secrets. Earlier Deploys that failed, were cancelled or timed out
  on the device, or installed the very same version with the same settings, are
  passed over; an Uninstall ends the history. Devices that go back to different
  Deploys get one rollback Deploy each (largest group first); devices with no
  earlier working Deploy (a first install, or only failed attempts before) are
  left as is and listed in `skipped`. If no device has one the call returns
  `422 no_previous_deployment` (use [Uninstall](#uninstall) to remove it instead).
- OS updates roll back the same way: each device installs its previous OS and reboots
  into it. For a device's first OS deploy, the previous Deploy is the newest Deploy of the
  OS it was flashed with, when one exists ([OS updates](os-updates.md#rolling-back-a-deploy)).
- Each group's Deploy is created on its own. If the first one fails, the call
  returns that error and nothing changed. If a later one fails, the call still
  returns `201` with the Deploys that were created, and lists the group that
  failed (`previous_deployment_id`, `device_ids`, `code`, `message`) in `failed`; those
  devices were not rolled back.
- A Deploy cannot replace a workload of another kind under the same name (a
  container `web` and a Compose project `web`): `409 workload_kind_mismatch`.
  Use a different unit, container or project name (an override).

- `?device_id=` on `rollback`, `rollback-preview`, `uninstall` and `uninstall-preview` acts on that one
  device; its other devices keep the Deploy, which can still be resumed, retried or rolled back. The
  device page uses it. **Retry failed** and a rollback of the whole Deploy leave out devices that got a
  later Deploy of the software, or had it uninstalled (`409 deployment_replaced` when none is left).

### Uninstall

**Uninstall** (`deployment.uninstall`: owners and admins; developers can deploy and roll back but
not uninstall) removes a Deploy's software from its devices for good.

- It acts on the devices where this Deploy is still current: the one they run or are getting, or
  one whose own uninstall is waiting or failed (an uninstall order belongs to its Deploy until a new
  Deploy writes the device's software, so another Deploy's Uninstall cannot replace it or its data
  choice). Devices that moved on to another Deploy of the same workload,
  never installed it, or run a meteorcli that cannot uninstall are left alone and listed in
  `skipped` with the reason. With none left the call returns `409 nothing_to_uninstall`.
- An in-progress or paused Deploy must be cancelled (or finish) first:
  `409 deployment_still_in_progress`. Only Deploys MeteorCloud's agent installs (provider `native`)
  can be uninstalled.
- An OS update cannot be uninstalled (`409 deployment_not_uninstallable`): a device always runs an
  OS. Roll it back, or deploy another OS version.
- Each device's desired software is cleared and a `workload_uninstall` action is queued in the same
  transaction, so the device never sees the workload as desired again. The device stops it and
  removes what MeteorCloud deployed: the container (label `meteorcloud.workload`) or the Compose
  project (`compose down --remove-orphans`) and its directory with the env files, or the
  systemd unit of an [old service](artifacts.md#systemd-services); then each image those containers ran that no other container uses, its application token,
  and its cached download. Bind-mounted host paths are never touched.
- An order that reaches a device after a newer Deploy of the workload was applied there leaves that
  Deploy in place and reports `done`.
- **Also delete its data** (`delete_data: true`, off by default) removes the workload's volumes
  too (`docker rm -v`, `compose down --volumes`, then named volumes no other container mounts;
  a Compose project with no container left is searched by its label). This cannot be undone.
- The console sends the devices it showed: if another device runs the Deploy by then (a later
  Deploy was rolled back to it, say), the request is refused and the dialog shows the new list.
- Offline devices uninstall when they come back: the order waits up to 90 days (other device
  actions expire after an hour).
- The detail page shows each device's uninstall (`uninstall_state`: `pending`, `sent`, `done`,
  `failed`, with `uninstall_error`). On `done` the device's software row is deleted; on `failed` it
  shows the error and **Uninstall** can be run again.
- After an Uninstall (`uninstalled_at` on the Deploy), **Rollback**, **Resume** and
  **Retry failed** return `409 deployment_uninstalled`. Deploy again (a new Deploy) to reinstall an
  app. An [old systemd service](artifacts.md#systemd-services) cannot be installed again: move the
  program into a container first.

### Compared with Balena and Mender

We follow **Mender**'s model: phased, pull-based Deploys. Devices fetch
desired software on their own schedule, a Deploy rolls out to the fleet in
phases, and offline devices pick up the new version when they return. Where Mender
schedules phases by start time, MeteorCloud phases advance on results: every
activated device finished, the soak delay passed and the failure rate is under
budget. **Balena** moves a whole fleet to a release (with per-device pinning)
rather than running phased campaigns. Image-based A/B root filesystem updates
are `os_update` artifacts ([OS updates](os-updates.md)): the Mender client runs
on the device in standalone mode, and MeteorCloud plays the server's role
(rollout, health gate, history).

## Provider

| Value | Meaning |
|-------|---------|
| `native` (default) | MeteorCloud writes desired software; agents download/apply |
| `none` | Deploy routes return 404 |

The port is `DeploymentProvider` in `app/ports/deployment.py`; the adapter is
`app/adapters/native_deployment.py`. Domain services must not import vendor
clients directly. The earlier `mender` provider stub is gone: A/B OS updates are
the `os_update` artifact kind on the native provider ([OS updates](os-updates.md)).

## UI

**Deployments** in the organization menu: list, detail, and a Deploy wizard
(artifact version → settings → devices/groups → review).

The list filters by **Artifact** (every version of it, `artifact_name=`) and by device
(`device_id=`, from **All Deploys of this device** on a device's Deployment history), so the
track of one app or one device is a click away. Under each version the list shows what that
Deploy replaced on its devices (`previous`: `from kidapp 2`, linked to that Deploy): for a
rollback, the version it went back from; for an update, the version a rollback of it returns to.

**Version numbers.** An image tag such as `latest` is not a version. When the chosen version
has no number in it, the wizard asks for one, suggested as the artifact's newest number plus
one (`1.0.3` → `1.0.4`) and refused if that version exists. On **Deploy** it saves the same
image as that numbered version (`POST …/artifacts/{id}/versions`) and deploys it, so each
Deploy names a version you can tell apart and roll back to. A new stack version in the stack
builder is filled in the same way.

Each row of the list, and the detail page, has the actions its state allows:
**Retry failed** (failed devices), **Rollback** (paused or finished, not rolled back yet, and
not a first install; a failed first install says to use **Uninstall** instead),
**Pause** (batched or phased, in progress), **Resume** (paused) and **Cancel** (in progress
or paused). Rollback opens a dialog from `rollback-preview`: how many devices go back to
which version, and which are left as is, before anything changes. The detail page also offers
**Uninstall** to owners and admins on finished Deploys: its dialog (from `uninstall-preview`)
lists the devices it acts on and those left as is, with an **Also delete its data** checkbox. Each row shows a progress
bar of succeeded, failed and installing devices.

**Deploy again** on a Deploy's page opens the wizard with its version (also one older than the
versions listed), settings, secrets (`secrets_from_deployment_id`), targets (device-type targets
are kept; change them in Advanced YAML) and its whole rollout (batch size, phases, threshold,
concurrency, timeout) filled in; change any of them first, for
example pick another version. On the **Targets** step, **Devices running {artifact}** selects
the devices on the newest Deploy of that artifact (`GET …/artifacts/{id}/devices`) and copies
its settings; devices on other Deploys run other settings, so they are named and left for their
own **Deploy again**, so moving a fleet to a newer or a previous
version keeps its ports, env and secrets.

Opening the wizard for an artifact that is already deployed (without **Deploy again**) does the
same by itself: it copies the settings and secrets of the newest Deploy of that artifact (on the
chosen devices, if any) and, when no target is chosen yet, its devices, so a new version only
needs **Next**. The first step says what was copied.

**Update to {version}** on a device's **Software** tab shows when a newer version of the
artifact a workload runs was uploaded (the newest one for the device's type; `newer` in
`GET …/devices/{id}/software`). It opens the wizard with that version, that device only, and the
settings and secrets of the workload's current Deploy. Each workload also shows its version.
Under **Desired** (and **Installed**, while the device still runs an earlier Deploy) a link opens
the Deploy the version came from, where it can be rolled back, uninstalled or deployed again.

The **Settings** step starts from the artifact version's install defaults and shows the
[settings of its kind](../registry.md#settings-of-a-container): a single container has
ports, environment and secret values, volumes, and under Advanced devices, host paths,
privileged mode and memory/CPU limits; a stack has values (plain or secret) for its
`${NAME}`s. Docker and Compose apps receive
SDK environment and a token automatically. Other spec fields such as command or `health_check`
stay as on the artifact, or as on the earlier Deploy when you **Deploy again**. Only what
differs from the defaults is sent as `overrides`; secrets reused from an earlier Deploy
show as rows that keep their value until you type a new one or remove the row. Device access the target's device type does not
allow shows in the review as a skipped device. The **Review**
step asks the server for a preview: what each device runs now and whether it installs or is
skipped (and why), plus the settings devices get. The review
step picks **Immediate**, **Batched** or **Phased** (presets
`Canary 1, then all` and `1 / 10% / 100%`, with an Advanced section for the
failure threshold, max concurrent and pending timeout). The wizard defaults
are batch size `5` and max concurrent `50` (only binds when a phase holds
more than 50 devices). **Advanced YAML**
starts from the wizard's choices; once you edit the YAML it is kept until you
press **Fill from wizard**; `overrides` can be set there. You can also start a Deploy
with the **Deploy** button of an artifact version (the version is preselected) or from a
device's Software tab (the device is preselected).

While any Deploy on the current page is in progress or paused, the list
and the detail page poll every 5 seconds (progress arrives with device
heartbeats, so there is no push channel). Each device row on the detail
page has a **Logs** link that opens that device's Access tab with this Deploy's
logs already selected (`/devices/{id}?tab=logs&kind=…&workload=…#device-logs`).
Only one log session opens, and only on click.

## After you deploy

The Deploy detail page shows three things per device, and they are separate:

- **Install** — did the agent install the version? A Deploy is **Succeeded**
  once every device reports it in-sync. It stays Succeeded even if
  the process stops later.
- **Health** — is it running now? The agent checks on every heartbeat
  (container or every compose service running and
  passing its Docker `HEALTHCHECK`). `Unknown` while a `HEALTHCHECK` is
  still starting or before the first report.
- **URL** — only when this Deploy created an endpoint. `ready` needs install
  in-sync, health healthy and the WireGuard tunnel up.

The legend sums these up, for example `8/10 installed · 7 healthy · 1 URL ready`.
The page refreshes every 5 s while the Deploy runs or is paused and every 30 s after.

**Retry failed** is for install failures only. If the software crashes after a
successful install, the agent does not reinstall it (unless the container or
compose project was removed entirely): the device shows
**Unhealthy** with a short error. On the device's **Software** tab, **View logs**
opens the Access tab with that app's logs already selected. **Refresh** reloads
desired and installed software. The Logs window on Access does the same for any source.

## Related

- [Artifacts](artifacts.md)
- [Automatic rollback on each device](rollback.md)
- [Heartbeat](heartbeat.md)
- [meteorcli](../meteorcli.md) (install on a device)
- [RBAC](../authorization/rbac.md)
