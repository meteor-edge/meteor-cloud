# Device agent contract v1

How `meteorcli` on a device talks to MeteorCloud: HTTP to the control plane
(`/api/v1/agent/*`) and MQTT to the broker (`devices/{device_id}/...`). Any agent,
Python or Go, must speak exactly this.

- **Schemas:** [`schemas/agent/`](schemas/agent/) (JSON Schema 2020-12). The map of
  route or topic to schema is [`schemas/agent/index.json`](schemas/agent/index.json).
- **Examples:** [`tests/agent-contract/recordings/`](../tests/agent-contract/recordings/)
  hold real exchanges of the agent, with ids and secrets replaced by placeholders.
- **Checked by:** the control-plane tests (every `/api/v1/agent/*` answer in
  `src/control-plane/tests` is validated against the schemas) and the agent contract
  suite ([`tests/agent-contract/`](../tests/agent-contract/README.md)).

## Rules that apply everywhere

| Rule | Detail |
| --- | --- |
| Protocol version | Every agent request sends `X-Meteor-Agent-Protocol: 1` and `User-Agent: meteorcli/<X.Y.Z>`. A request without them is treated as protocol 1 (older agents). |
| Additive changes | New fields, routes, action kinds and deploy kinds keep protocol 1. Removing or renaming a field, or changing its meaning, needs protocol 2. |
| Unknown fields | Both sides ignore fields they do not know. Agents keep unknown keys when they rewrite a stored file. |
| Unknown kinds | An action or deploy kind the agent does not know is reported `failed` with an error that starts with `Unsupported` (case-insensitive), never silently dropped. |
| Errors | Every non-2xx JSON answer is `{"error": {"code": "...", "message": "..."}}`. Agents branch on `code`, never on `message`. |
| Auth | Device routes take `Authorization: Bearer <device token>`. Enrollment-key routes take `Authorization: Bearer <API key>`. Credentials travel only in headers, never in a URL. |
| 401 / 403 | On a device route: the credential is invalid or revoked. The agent stops using it and waits to be enrolled again; it does not hammer the server. |
| Retries | A failed heartbeat (network error, 429, 5xx) is retried with exponential backoff and jitter: 1 s doubling to 60 s, each delay multiplied by a random factor 0.5 to 1.0. Other calls are tried again on the next cycle. Agents should honour `Retry-After` (seconds) on 429/503. |
| Transport | HTTPS with TLS 1.2+ in production, system CAs plus an optional pinned CA. MQTT always uses TLS. |
| Secrets | Device token, MQTT password, claim secret, API key, Wi-Fi and user passwords are never logged. |

## Getting an identity

### Registration token

`POST /api/v1/agent/register` with `{"token": "...", ...inventory}` and no
Authorization header. Answer `201`: `device_id`, `device_token`, `organization_id`,
`name`, `heartbeat_interval_seconds`, optional `mqtt` (connect info). Registering the
same hardware again must send the current `device_token` in the body, and only to
the server that issued it.

### Enrollment API key (approval)

1. `POST /api/v1/agent/enroll/check` (body `{}`, also `GET`): the key is valid; which organization.
2. `POST /api/v1/agent/enroll/request` with inventory and optional `name`. Answer `201`: `request_id`,
   `claim_secret`, `status: pending`, `poll_interval_seconds`. Store both; they survive a reboot.
3. `POST /api/v1/agent/enroll/poll` with `{"request_id", "claim_secret"}` and no Authorization
   header, every `max(10, poll_interval_seconds)` seconds. `pending` keeps polling, `approved` carries
   the identity (exactly once), `rejected` and `expired` end the request. `429` with `Retry-After` slows down.

After success the agent stores the identity and starts working; nobody has to start it by hand.

## The heartbeat

`POST /api/v1/agent/heartbeat`, by default every 60 s; the answer's
`heartbeat_interval_seconds` sets the next interval. Body: inventory, `capabilities`,
and `software_report` when there is something to report. While a download runs, a
heartbeat may carry only `software_report` (progress).

The answer says that work waits: `wifi_pending` (collect from `GET /network/wifi`)
and `actions_pending` (collect from `GET /actions`). Desired software is listed by
`GET /software` on each cycle. Heartbeats never wait for deploy work.

The answer also carries `public_id`, the device's short public ID (`k7m2x`, lower-case
letters and digits, at most 16). The agent keeps it in `device.json` and answers mDNS
questions for `meteor-<public_id>.local` on its LAN interfaces (UDP 5353, A records
only), unless `config.json` has `"local_name": "off"`. Older servers leave it out.

### Capabilities

```json
{
  "systemd": true, "docker": true, "docker_compose": false, "wireguard": true, "ssh": true,
  "actions": ["reboot", "shutdown", "set_password", "add_user", "update_agent"],
  "deploy_kinds": ["systemd", "docker", "docker_compose"],
  "deploy_features": ["registry", "run_options", "compose_registry", "compose_secrets", "host_access", "systemd_bundle", "local_bus"],
  "modules": {"heartbeat": {"state": "running", "restarts": 0}, "deploy": {"state": "parked", "restarts": 5, "last_error": "..."}},
  "board": "raspberry-pi", "unsupported": {}
}
```

- Booleans: the runtime or tool is installed on this device. The server skips a deployment
  whose runtime is reported `false`.
- `actions`, `deploy_kinds` (new in v1, additive): what this agent's code can do. The server
  refuses to queue an action kind the agent did not list (`409 action_unsupported`) and skips
  a deployment whose kind is not listed. Without the list every kind stays allowed.
- `container_engine` (new in v1, additive, optional): the engine behind Docker's API (`docker`, `podman`, …).
- `deploy_features` (new in v1, additive): optional deploy settings the agent applies: `registry`
  (`spec.registry`), `run_options` (`volumes`, `resources`, `secret_env`), `compose_registry`
  (`registry_images`), `compose_secrets` (`secret_env` on a `docker_compose` item), `host_access`
  (`devices`, `binds`, `privileged` on a `docker` item), `systemd_bundle` (`files` on a `systemd`
  item), `local_bus` (`local_bus` on a `docker_compose` item). The server does not deploy
  settings that need a feature an agent with `deploy_kinds` did not list.
- `modules` (new in v1, additive, optional): module name to health (`running`, `starting`,
  `waiting`, `failed`, `parked`, `stopped`). The Go agent sends it; older agents may omit it.
- `os_updates` (new in v1, additive): `true` when the device runs an A/B OS image and can take
  full OS updates (`os_update` deploys), `false` on a stock image. Older agents omit it (unknown).
- `os` (new in v1, additive, optional): sent only by a device running an A/B OS image
  (`/usr/lib/meteorcli/os-image.json`, or a stock Kairos install: `/etc/kairos-release`): `engine` (`mender` or `kairos`), `engine_version`,
  `device_type`, `booted` (the running OS's `artifact_name`), `version`, `active_slot`, `pending`,
  `explicit_commit`, `data_free_bytes`, `root_mode` (`ro-overlay`, `ro`, `rw`) and `phase`. Such an
  agent also lists `os_update` in `deploy_kinds`. The server sends `os_update` items only to devices
  whose `os.engine` matches; a device without `os` is skipped, unlike other kinds.
- `board` (new in v1, additive, optional): the detected board family, `raspberry-pi`, `jetson`,
  `beagleboard`, `x86` or `other`. The same names as a device type's `family`.
- `unsupported` (new in v1, additive): feature to a sentence that says why the device cannot use
  it, for example `{"temperature": "No temperature sensor found on this device.", "os_updates":
  "..."}`. Keys the agent sends today: `temperature`, `gpu`, `os_updates`. An empty object means
  nothing is missing; older agents omit it, which means unknown, not unsupported. A missing
  reading never stops the heartbeat, metrics, enrollment or deploys.

The server stores the object as sent (unknown keys kept). It cleans the three lists it reads:
a value of the wrong type is dropped, a module with an unknown state is left out, and lists
and errors are cut to size, so a malformed value never fails the heartbeat. A heartbeat
without `capabilities` keeps the last report.

## Routes

All under `/api/v1/agent`. Request and answer schemas: `schemas/agent/http/<name>.json`.

| Method and path | Auth | Request | Answer |
| --- | --- | --- | --- |
| `POST /register` | token in body | `register.request` | `201` `register.response` |
| `POST /enroll/check` (also `GET`) | API key | `{}` or no body | `200` `enroll-check.response` |
| `POST /enroll/request` | API key | `enroll-request.request` | `201` `enroll-request.response` |
| `POST /enroll/poll` | claim secret in body | `enroll-poll.request` | `200` `enroll-poll.response` |
| `POST /heartbeat` | device | `heartbeat.request` | `200` `heartbeat.response` |
| `GET /mqtt` | device | | `200` `mqtt.response` |
| `POST /mqtt/credentials` | device | `{}` or no body | `200` `mqtt-credentials.response` |
| `GET /software` | device | | `200` `software.response` |
| `POST /software/snapshots` | device | `software-snapshots.request` | `200` `software-snapshots.response`; `404` = older server |
| `GET /signing-keys` | device | | `200` `signing-keys.response`; `404` = server does not sign |
| `GET /artifacts/{artifact_id}/download` | device | | `200` bytes, or `302` to storage |
| `POST /connectivity/wireguard` | device | `connectivity-wireguard.request` | `200` `connectivity-wireguard.response` |
| `GET /network/wifi` | device | | `200` `network-wifi.response` |
| `POST /network/wifi/report` | device | `network-wifi-report.request` | `200` `network-wifi-report.response` |
| `GET /actions` | device | | `200` `actions.response` |
| `POST /actions/report` | device | `actions-report.request` | `200` `actions-report.response` |
| `POST /applications/credentials` | device | `applications-credentials.request` | `201` `applications-credentials.response` |
| `POST /registry/pull-token` | device | `registry-pull-token.request` | `200` `registry-pull-token.response` |
| `POST /software/secrets` | device | `software-secrets.request` | `200` `software-secrets.response` |

`GET /api/v1/health` (no auth) is used to check that the server is reachable, for
example after joining a new Wi-Fi network.

### MQTT settings

On each cycle the agent compares `GET /mqtt` `config_version` with the version of its
stored MQTT config. When they differ it calls `POST /mqtt/credentials` (the old
password stops working) and reconnects. `enabled: false` stops the MQTT session.
`404` (an older server) keeps the stored config.

### Desired software and downloads

1. `GET /software` lists items (`workload_key`, `kind`, `deployment_id`, `artifact_name`, `artifact_version`, `artifact_id`
   (uploaded files only; `null` for images), `revision`, `spec`,
   `artifact_sha256`, `key_id`, `signature`).
2. Signed items are verified before anything is downloaded: Ed25519 over
   `"meteorcloud-desired-v1\n"` + canonical JSON of the signed fields, with an organization key from
   `GET /signing-keys`, pinned on first use; a new key is trusted only when a pinned key endorsed it.
   See [docs/fleet/signed-updates.md](../docs/fleet/signed-updates.md).
3. `GET /artifacts/{id}/download` with `X-Meteorcli-Redirect: 1`. The answer is the bytes with
   `X-Checksum-SHA256`, or `302` with `Location` and `X-Checksum-SHA256`. The agent follows the redirect
   **without** the Authorization header, refuses `http` after `https`, and checks the SHA-256 (and the
   signed `artifact_sha256`).
4. Progress and results go in `software_report`: `sync_status` `updating` (with `progress_percent`, and
   `phase` `downloading`, `installing` or `verifying`; `verifying` with `health` `healthy` means the
   workload answers and its app address may open while the agent goes on watching it),
   `in_sync`, `failed` (with `last_error`), `rolled_back`; `health` `unknown` / `healthy` / `unhealthy`.
   `revision` (new in v1, additive) is the item's revision: a result for an older one than desired does
   not change the status of the newer deploy. The agent refuses an item older than the revision it applied
   for that workload (a replayed order) with `failed` and `applied_revision` (new in v1, additive): that
   revision, or the revision an uninstall ended for an item it ignores because of one. The server's count
   can be behind the device's (the device was removed and enrolled again, the database was restored): for
   a report about the current revision with `applied_revision` at or above it, the server gives the
   still-desired Deploy `applied_revision + 1` and signs it again. For agents without the field, the
   server reads the revision from the refusal's `last_error` ("Desired revision N is older than applied
   revision M; refusing rollback.").

5. A `docker` item whose signed `spec.registry` is `meteorcloud` (new in v1, additive) names an image in
   the organization's registry, always with `spec.image_digest`. If the image is not on the device, the
   agent calls `POST /registry/pull-token` with the `workload_key`, pulls `image@digest` with the answer
   in a temporary Docker config, deletes it, and runs the container without pulling. The password works
   only for that repository, only to pull, for 30 minutes, and only while the item is desired; `404
   registry_image_not_desired` otherwise. The agent sends it only to the registry named in the answer,
   and only when that is the image's own host.

6. A `docker` item with `spec.secret_env` (a list of names; new in v1, additive) gets the values from
   `POST /software/secrets` with `workload_key` and `deployment_id`, for the desired Deploy or one that ran
   on the device before (a rollback). The agent refuses an answer whose names are not exactly that list,
   and keeps no copy. `spec.volumes` (`name:/path[:ro]`, named volumes prefixed with the container's
   name) and `spec.resources` (`memory_mb`, `cpu_millis`) are also additive. So are the host access
   settings (feature `host_access`): `spec.devices` (`/dev/name` or `/dev/name:/dev/name[:rwm]`, each a
   `--device`), `spec.binds` (`/path/on/device:/path/in/container[:ro|:rw]`, each a `-v`, never the whole
   file system or a mount at `/run` or `/run/secrets`) and `spec.privileged` (`--privileged`). The server
   sends them only when the device's type allows each of them (`capabilities.stack`).

7. A `docker_compose` item with `spec.registry_images` (`host/namespace/web:1.0@sha256:…`; additive) needs
   those images from MeteorCloud's registry: the agent pulls each by digest with the pull token, which
   then covers all of them, and tags it locally before `compose up`.

8. An `os_update` item (new in v1, additive) is an A/B OS update, always with `workload_key` `os`
   ([docs/fleet/os-updates.md](../docs/fleet/os-updates.md)). `spec.engine` is `mender` or `kairos`;
   `spec.artifact_name` is what the device reports as booted once the update took; `spec.commit_timeout_seconds`
   is how long the new OS has to pass its checks. Mender items carry an artifact (a `.mender` file); the agent
   downloads it with `Range: bytes=<n>-` to resume an interrupted download (a server may answer `200` with
   the whole file instead). Kairos items have `spec.registry` `meteorcloud`, `spec.image` and
   `spec.image_digest`, pulled with the pull token for workload `os`. Reports carry `phase`
   (`downloading`, `installing`, `rebooting`, `verifying`, `rolling_back`) while the update runs; the
   device reboots once (twice on a rollback) and then reports `in_sync` (committed) or `rolled_back` /
   `failed`. While the OS is swapped, other items wait and are reported `pending`.

9. A `docker_compose` item with `spec.secret_env` (additive, feature `compose_secrets`) gets the values the
   same way as a `docker` item (step 6). The agent writes them, with `spec.env`, to the project's
   `.env.meteorcloud` (mode 0600, root only), which `compose up` reads for `${NAME}` references. A version
   without env and secrets removes that file.

10. A `docker_compose` item with `spec.files` (additive; a list of `{path, size_bytes, sha256}`) is a stack
   bundle: the artifact is a zip with `compose.yaml` and those files. The agent unpacks it into
   `releases/<first 16 hex of the artifact SHA-256>/` in the project directory, refuses it when any file
   differs from the list (size, SHA-256, an extra or missing file, a link), and only then points the
   project's `compose.yaml` (a symlink) at the release. Only once `compose up` succeeds does it prune:
   it keeps this release and the one the services ran on before (for a rollback), and removes the
   rest; a plain Compose file brought up removes them all. Agents without this unpack the zip into
   the project directory, which also works. `releases/` is reserved: a zip without `spec.files` may
   not write into it.

11. A `systemd` item with `spec.files` (additive, feature `systemd_bundle`; a list of `{path, size_bytes,
    sha256, executable}`, `executable` only when true) is a systemd bundle: the artifact is a zip with the
    unit at its root, named `spec.unit_name`, and those files. The root helper unpacks the files into
    `/opt/meteor/apps/<unit_name without .service>/releases/<first 16 hex of the artifact SHA-256>/`
    (owned by root, files 0644 or 0755 when `executable`, folders 0755), refuses it when any file differs
    from the list (size, SHA-256, an extra or missing file, a link or device), and only then points
    `/opt/meteor/apps/<name>/current` (a symlink) at the release, installs the unit and restarts it. It
    keeps that release and the one `current` pointed at before (for a rollback), and removes the rest. A
    release that is still there and still matches is used again. Removing the unit (a removed workload,
    `workload_uninstall`) removes `/opt/meteor/apps/<name>`; a plain unit installed in its place removes it
    too. Agents without the feature would install the zip as the unit file, so the server skips them.

12. A `docker_compose` item with `spec.local_bus: true` (additive, feature `local_bus`) joins the device's
    shared local network: before `compose up` the root helper creates the Docker network `meteor-local`
    (`--internal`, label `io.meteorcloud.local-bus=1`) when it does not exist, and refuses the deploy when a network of that name exists that is not internal or lacks the label. The compose file declares it
    as an external network (`networks: {meteor-local: {external: true}}`) and attaches the services that
    use it. The network is internal: nothing on it is reachable from outside the device and it gives no
    way out, so a broker on it publishes no host port. Only that one name is created, and it is never
    removed (other stacks may still use it). MeteorHub apps use it to reach the local Mosquitto by the
    name `mosquitto`. Agents without the feature would fail `compose up` on the missing network, so the
    server skips them.

Deploy kinds today: `systemd`, `docker`, `docker_compose`, `os_update`. The cloud no longer creates
`systemd` items: it only sends the ones from before that (current, or after a rollback).

A workload the user stopped from the console is reported `in_sync` with `health` `unknown` and
`stopped_by_user: true` (new in v1, additive). The agent neither health-checks nor re-applies it, and
stops it again when something else started it, until `workload_start`, `workload_restart` or a new
Deploy or revision.

### Workload snapshots

`POST /software/snapshots` (new in v1, additive) sends what one installed workload is made of: its
containers with images, ports, mount paths and networks, or its systemd unit. One workload per request
(the key is in the body: workload keys are free text), at most 64 KiB; what does not fit is cut and
`truncated` is set. The agent sends one when something changed (it looks every minute), every 5 minutes,
and for `workload_snapshot`. Environment variables, commands and labels that are not MeteorCloud's are
never read. `managed: false` means the device would refuse restart, stop and start, because the workload
was deployed by an older agent. `stats`, volume `size`, container `size_rw` and `log_size` (new in v1, additive) and `disk` are readings: they
do not cause a snapshot by themselves. `disk` is Docker's space on the whole device in totals, without names.

### One-off actions

`GET /actions` hands each action out once and may contain passwords. Kinds today:
`reboot`, `shutdown`, `set_password`, `add_user`, `update_agent`, `restart_module` (with
`module`: restart that agent module; a parked one runs again) and `run_diagnostics` (the
agent's `doctor` report). Results go to `POST /actions/report` as `done` or `failed`
(+ `error`, at most 500 characters; `run_diagnostics` adds `output`, plain text without
secrets, at most 16000 characters). `restart_module` and `run_diagnostics` are new in v1
(additive); an agent that does not know them reports them `failed: Unsupported…`.
`workload_restart`, `workload_stop`, `workload_start` and `workload_snapshot` (new in v1, additive) act on
one installed workload, `workload_key`; the first three may name one `service` of a compose workload.
`free_space` (new in v1, additive) removes Docker's build cache, old system logs and every image no container
uses, and reports how much that freed as `output`.
`workload_uninstall` (new in v1, additive) removes one workload for good: its containers and the images
no other container uses, its compose project and directory, or its systemd unit and the files of its bundle;
with `delete_data` also its volumes, or for a unit what `systemctl clean --what=all` removes (its
`StateDirectory=`, `CacheDirectory=`, `LogsDirectory=` and the like). The server stops listing the workload as desired before it hands the action out, and
`revision` is the desired revision the uninstall ended: afterwards the agent ignores a desired item of
that workload with this revision or older (a list fetched before the uninstall) and reports it `failed`
with that `revision` and `health` `unknown`, so the server drops the report when it has moved past that
revision. The server therefore never gives a workload a revision at or below one an uninstall ended, also
after it deleted the workload's row. A workload the device does not have is reported `done`. An uninstall waits for a device that is offline (days, not an hour).
The device changes only what it can prove MeteorCloud deployed (docker: the label
`meteorcloud.workload`; compose: the project's directory in Compose's own labels; systemd: a record the
root helper keeps) and fails the action otherwise, or while a deploy runs.
`reboot` and `shutdown` are reported `done` **before** they run. `update_agent` is
reported once the update has settled, on a later heartbeat.

### Wi-Fi

`GET /network/wifi` lists `apply` / `remove` changes, with passwords. A change with
`connect_now` is kept only if `GET /api/v1/health` answers on the new network, else the
old settings come back (`rolled_back`). `POST /network/wifi/report` sends `results`
(`applied`, `removed`, `rolled_back`, `failed`) and, when it changed or every few
minutes, `status`. Reports never contain a password.

### WireGuard

`POST /connectivity/wireguard` registers the device's public key (the private key never
leaves the device) and SSH facts; the answer has the tunnel settings and the SSH
gateway key or CA. When the agent starts trusting a CA it calls again at once with
`ssh_ca_public_key`. `404 connectivity_disabled` skips the tunnel; `403
connectivity_revoked` or `wireguard_key_changed` tears it down until an operator re-enrolls.

## MQTT

Client id `device-<device_id>`, username and password from the MQTT config, TLS
always. Only these topics; anything else is denied by the broker policy.

| Topic | Direction | QoS | Retained | Schema |
| --- | --- | --- | --- | --- |
| `devices/{id}/commands` | server to device (subscribe) | 1 | no | `mqtt/commands.json` |
| `devices/{id}/commands/result` | device to server | 1 | no | `mqtt/commands-result.json` |
| `devices/{id}/status` | device to server | 1 | **yes** | `mqtt/status.json` |
| `devices/{id}/metrics` | device to server, every 60 s | 1 | no | `mqtt/metrics.json` |
| `devices/{id}/events` | device to server | 1 | no | `mqtt/events.json` |

- **status:** `{"status": "online", "timestamp", "agent_version", "uptime_seconds"}` after every
  connect and once more about 2 s later; last will and a clean stop publish `{"status": "offline"}`.
- **commands:** `{"type": "ping", "command_id"}` is answered on `commands/result` with
  `{"command_id", "status": "completed", "result": {"message": "pong"}}`. `{"type": "sync_desired",
  "revision"}` is a hint that desired software changed; acting on it early is optional (the next cycle
  fetches `GET /software` anyway). `{"type": "sync_actions"}` (new in v1, additive) is the same hint for
  `GET /actions`. Unknown types and unparsable messages are ignored.
- **metrics:** best-effort readings (`cpu_percent`, `memory_percent`, `disk_percent`, `temperature_c`,
  load, network rates, `wifi_signal_dbm`, `agent_errors`) plus flat app keys `app.<name>.<field>`. What uses the disk (`storage_*_bytes`, and
  `docker_disk_used_bytes` / `docker_disk_total_bytes` when Docker's data is on a disk of its own; new in
  v1, additive) is measured every 30 minutes and repeated in between.
- **events:** `{"type", "timestamp", ...}`: app lifecycle (`app.started`, `app.exited`,
  `app.restarted`, `app.oom_killed`, `app.healthy`, `app.unhealthy`, `app.crash_loop`,
  `app.removed`, all with `app`, and `workload_key` for a container MeteorCloud deployed) and journal warnings (`log`, with `message`).

## Changing the contract

1. Change the schema under `schemas/agent/` and this page in the same PR. Request schemas carry the
   same length, range and count limits as the API's request models; a control-plane test fails when they differ.
2. Additive change: protocol stays 1. Breaking change: protocol 2, and the server must keep
   serving protocol 1 until no agent uses it.
   One exception so far: issue #165 replaced the release fields (`release_id`, `release_name`,
   `release_version`, `installed_release_id`) with Deploy fields (`deployment_id`, `artifact_name`,
   `artifact_version`, `installed_deployment_id`) within protocol 1, before any production agents
   existed. Server and agent must be updated together across that change.
3. Run `make backend-test` (validates the control plane) and `make agent-contract-test`
   (validates the agent); re-record with `AGENT_CONTRACT_MODE=record` when an exchange changed on purpose.
