# MeteorHub: ready-made apps for devices (plan)

Status: plan only, nothing built. Checked against `master` at `db3f119` (2026-12-23). Versions and digests were read from Docker Hub and GHCR on 2026-12-23.
Related issues: #232 (Meteor Store), #144 (protocol connectivity). Where this plan and those issues differ, this plan wins. It follows shahab's briefs of 2026-12-23 (plan prompt at 11:02 and follow-up at 11:19 Berlin time).

## 1. Summary

- **MeteorHub** is a place in the console (**Software → MeteorHub**) that holds apps we have already built and checked. A user picks an app, fills in a short form, picks a device or a group and clicks **Install**. They can also get a **web address** (URL) for the app's own page. Nothing is uploaded.
- MeteorHub apps are **separate from the user's own artifacts**: their own page, their own API (`/hub`), and they never appear in the Artifacts list. Uploads, registry pushes and the stack builder keep working as they do today.
- **Preloaded:** the catalog is a set of files in this repo that ship inside the control-plane image. When the stack starts (`make dev`, `make up`, Helm), MeteorHub already lists every initial app. There is no seed step, and nothing is written to the database until someone installs an app.
- **Latest versions:** every image is pinned by digest, which keeps installs and rollbacks exact. A weekly GitHub workflow finds newer upstream releases and opens a PR that bumps the version and digest. Catalog checks and the MeteorHub end-to-end test run on that PR. When it is merged, the next stack start offers the new version, and installed apps show **Update available**.
- **Right build for the device type:** each app lists architectures and, where it matters, **variants per device type**. For example, Frigate uses its Jetson build on Jetson boards, its NVIDIA build on x86 with a GPU, and its standard build on a Raspberry Pi. MeteorHub picks the variant for every target device. It blocks devices that can't run the app and says why.
- **Initial apps:** Mosquitto (local broker), MeteorCloud Bridge (ours, new), ThingsBoard IoT Gateway, Node-RED, ChirpStack (LoRaWAN), Zigbee2MQTT, Home Assistant, Z-Wave JS UI, Telegraf, InfluxDB 3 Core, Frigate (cameras with AI) and Uptime Kuma. Every license has been checked (section 12).
- **How it works inside:** an install renders a `docker_compose` stack and saves it as an organization artifact marked `hub_app`, hidden from Artifacts, then starts a normal Deploy. Signing, health checks, rollback, uninstall, secrets, endpoints (URLs) and the audit log are the ones we already have. The agent gets **no second install path**. Its only new feature is a shared internal network, so separately installed apps can reach the local broker.
- **Data path:** protocol app → local Mosquitto → MeteorCloud Bridge → **data API over HTTPS** → NATS JetStream `app.v1.<org>.<device>` → rules, storage and charts. There is one **thing message** format for every protocol.
- **Testing without hardware:** catalog checks, golden files for each protocol, simulators (Modbus, OPC UA, LoRaWAN), recorded Zigbee2MQTT messages, and one end-to-end CI job with the real `meteorcli` in a container. Apps stay **beta** until someone tests them on hardware.
- **Milestone 1** (PRs 1 to 6): MeteorHub page, ThingsBoard gateway, a simulated Modbus device, and the data visible in NATS and the console.

## 2. Current state (master `db3f119`)

| Building block | Where | What MeteorHub reuses |
| --- | --- | --- |
| Artifact kinds and sources | `src/control-plane/app/artifacts/kinds.py`, `models.py` | A hub install becomes a `docker_compose` artifact (source `file`, the rendered `stack.zip`). |
| Stack model (`StackService`, `DockerComposeSpec`): image + digest, ports, `expose`, volumes, `files`, devices, binds, `network_mode`, healthcheck, resources, `secret_env` | `app/artifacts/kinds.py` (lines ~448-690), `app/artifacts/stacks.py`, `app/artifacts/stack_bundles.py` | The manifest's services *are* `StackService`s. Rendering, digest pinning, the bundle zip and file checks already exist. |
| Artifacts for one or several device types (`device_type_ids`) | `app/artifacts/models.py` (`artifact_device_types`) | Each variant's artifact carries the device types it is for. |
| Device types with a **family** (`raspberry-pi`, `jetson`, `beagleboard`, `x86`, `other`) and board catalog | `app/devices/catalog.py`, `app/devices/models.py:64` | Variant matching by family and board. |
| Host access per device type (devices, host paths, host network, privileged) | `kinds.py` `StackHostAccess`, `host_access_problem`; `deployments/service.py` `_host_access_mismatch` | Blocks a USB stick or host network app on device types that don't allow it, with the reason. |
| Compatibility checks `unsupported_reason`, `missing_feature` | `app/deployments/service.py:295-388` | Extended with architecture, variants and `local_bus`. |
| Deployments: device, group and device type targets; phased rollout; health-gated rollback; uninstall with a data choice | `app/deployments/service.py`, `rollout.py`, `uninstall.py` | Install, update, rollback and uninstall are ordinary Deploys. |
| Deploy secrets (sealed, never in spec, API or audit) | `app/deployments/secrets.py` | Passwords from the form, generated passwords. |
| **Endpoints**: a public URL `<name>-<public ID>.<apps domain>` per app port on a device, over WireGuard, set with the Deploy (`EndpointSpec`) | `docs/fleet/endpoints.md`, `app/endpoints/`, `DeploymentCreate.endpoint` | "Get a web address" for a hub app. It works for `docker_compose` (it is refused only for systemd and OS updates). |
| "Run an app": a public image becomes an `external_image` artifact plus a Deploy in one request | `app/deployments/apps.py` | Precedent for creating an org artifact behind the scenes. |
| Application identity binding and the device-scoped token (`mca_`) | `kinds.py` `MeteorCloudBinding`; `app/applications/`; agent `internal/deploy/runtime/compose/compose.go` (`writeOverride`) | The Bridge's identity. The token goes to **every service of a stack**, so the Bridge is in a stack of its own. |
| Data API `POST /v1/messages` (per-message result, idempotent ids, 30-day window) | `contracts/data-plane-v1.md` | The Bridge's upload. |
| App events to NATS on `app.v1.<org>.<device>` (`DATAPLANE_APP_EVENTS_NATS`, off by default), rules with `RULES_APP_EVENTS` | `src/data-plane/go/internal/appevents/`, `docs/data-plane/jetstream.md`, `docs/rules.md` | Hub data reaches rules without new code. |
| App data charts (`app-streams`: at most 20 streams and 32 fields per device) | `docs/data-plane/device-telemetry.md#app-data` | Thing data in the console. |
| Permissions and the audit log | `app/authorization/catalog.py`, `app/audit/service.py` | New `hub.read` and `hub.install`. |
| Console: Software section | `console/src/components/Sidebar.tsx:265`, `console/src/components/{apps,deployments,workloads,stacks}` | New **MeteorHub** link and pages. |
| Cloud MQTT: default Mosquitto refuses `app_` logins | `contracts/data-plane-v1.md` | Why the Bridge uses HTTPS (section 8). |
| No YAML parser in the control plane, `jsonschema` is dev-only | `src/control-plane/pyproject.toml` | The manifest is TOML (stdlib `tomllib`), with no new dependency. |

**Gaps:** there is no hub; two stacks can't share a network; the token goes to every service of a stack; `DATAPLANE_APP_EVENTS_NATS` is off by default; there is no per-device-type choice of image; `app-streams` is capped at 20; there is no local full-stack CI job with a real agent (`e2e-full.yml` runs on AWS by hand).

## 3. Recommended design

```text
 Console (MeteorHub) ──HTTP──▶ Control plane
                                app/hub: catalog (files in the image) ─▶ pick variant per device type
                                         ─▶ render stack ─▶ org artifact (hub_app=…, device_type_ids)
                                         ─▶ Deploy (signed, health gate, rollback) [+ endpoint URL]
 Device (meteorcli) ◀──────────────────────── existing agent path
   docker network "meteor-local" (internal: no route out, no host ports)
   ┌──────────┐ ┌───────────────┐ ┌─────────────┐ ┌──────────┐ ┌──────────────┐
   │mosquitto │◀│ tb-gateway    │ │ zigbee2mqtt │ │ node-red │ │ home-assist. │ …
   └────▲─────┘ └───────────────┘ └─────────────┘ └──────────┘ └──────────────┘
        │ bridge user                      apps with a web UI publish one port ─▶ WireGuard ─▶ URL
   ┌────┴─────────────────┐
   │ meteor-bridge (ours) │── HTTPS, mca_ token ──▶ data API ──▶ ClickHouse, JetStream app.v1 ─▶ rules
   └──────────────────────┘
```

### 3.1 Catalog as files, preloaded with the stack

```
src/control-plane/app/hub/catalog/
  home-assistant/
    app.toml        # manifest (section 7)
    icon.svg
    README.md       # long description, what's tested, hardware checklist
    LICENSE.md      # upstream license text (or SPDX + link for long ones)
    files/          # config templates, mounted read-only (stack bundle files)
    test/           # sample config for the catalog check and the e2e test
```

- `app/hub/catalog.py` loads and validates every app once at control-plane start, and keeps them in memory. A broken catalog fails CI and start-up, never an install. The folder is in the image because `src/control-plane/Dockerfile` already copies `app/`.
- **Present from the first start:** the catalog is code, not data, so a fresh stack (Compose, Ansible, Helm, self-hosted, offline) shows MeteorHub with every initial app. No migration and no `make seed` is needed. Orgs get no rows until someone installs.
- **Versions:** `version = "2026.12.3-1"` is the upstream version plus our packaging revision. Older versions stay in `app.toml` as `[[history]]` (digests and file hashes) for one year, so "install an older version" and render-on-rollback stay possible. In practice rollback reuses the existing org artifact.
- **Templates:** stdlib `string.Template` (`${name}`), with one encoder per file type (`.json`/`.yaml` with `json.dumps`, `.toml` strings, plain `.conf` without line breaks). No loops and no logic. Lists come from `table` form fields, written as one JSON value.

### 3.2 Latest versions: automatic update PRs

Running `:latest` on devices would break exact rollbacks and signing, and it would let an upstream major release break a working config. So images stay pinned, and keeping them fresh is automated:

- Each `app.toml` has an `[upstream]` block: registry, repository, `tag_pattern` (for example `^\d{4}\.\d+\.\d+$`), `track = "minor"` or `"major"`, and the release notes URL.
- `.github/workflows/hub-update.yml` runs weekly and on demand. It runs `scripts/hub/update-catalog.py` (stdlib only, registry v2 API with anonymous tokens), which for each app:
  - finds the newest matching tag;
  - reads its index digest and platforms, and checks that every listed architecture and variant still exists;
  - writes the new version and digest into `app.toml` (moving the old one to `[[history]]`);
  - opens **one PR per app** (`hub: Home Assistant 2026.12.3 -> 2027.1.0`) with the release notes link.
- The PR runs the catalog checks (14.1) and the MeteorHub e2e test (14.3) for that app. Patch and minor bumps can be merged as they are. A new major version is labelled `needs-review`, because config templates may need changes.
- After merge, the next control-plane image has it. Installed apps show **Update available**. Nothing on a device changes until someone clicks Update (later, optionally, an auto-update policy).
- Self-hosted customers get new versions when they upgrade the control plane. A remote catalog feed is a later option (open question 11).
- The workflow needs "Allow GitHub Actions to create pull requests" in the repository settings, and it uses only `GITHUB_TOKEN`.

### 3.3 Hub apps versus the user's own artifacts

Artifacts belong to one organization (`organization_id NOT NULL`, CHECK constraints, signing per org, RBAC on every query).

| Option | How | For | Against |
| --- | --- | --- | --- |
| **A. Org artifact created at install, marked `hub_app` (recommended)** | Install renders the stack from the catalog version, variant and form values, and saves it in the org with `hub_app`/`hub_version`. Config changes and updates render new versions. | No change to deployments, signing, agent or RBAC. Rollback is exact. Same pattern as "Run an app". | A small stack zip per install and version. The Artifacts list must hide them. |
| B. Global artifacts (`organization_id` NULL) | One row per app version for the installation | Fewer rows | Touches every org-scoped query, CHECK constraint and signing path, which is a tenant-isolation risk (#217). Per-install config still needs new rows. |
| C. Copy the catalog into every org at start | Catalog rows per org | Simple reads | Clutter, and migrations on every catalog change |
| D. No artifact, the Deploy points at the catalog | New reference on `deployments` | No duplicate rows | `artifact_id` is NOT NULL, and download links, checksums and rollback all assume an artifact. A second install path in all but name |

**Recommendation: A.** New columns `artifacts.hub_app` and `artifacts.hub_version` (nullable, indexed). `GET …/artifacts` hides rows with `hub_app` set. Artifact names are `hub/<slug>` (or `hub/<slug>/<variant>`), so they never collide with a user's own.

### 3.4 Right artifact for each device type (variants)

Most images are multi-arch, so Docker already picks amd64, arm64 or armv7 from the index. Some apps need a **different image or settings per board**. The manifest handles that with variants:

```toml
[[variants]]                       # first match wins; the last one has no match = default
key = "jetson"
match = { families = ["jetson"], architectures = ["arm64"] }
image = { service = "frigate", tag = "0.18.1-tensorrt-jp6", digest = "sha256:…" }
services_patch = { frigate = { runtime_nvidia = true, environment = { FRIGATE_DETECTOR = "tensorrt" } } }

[[variants]]
key = "x86-nvidia"
match = { families = ["x86"], capabilities = ["gpu.nvidia"] }
image = { service = "frigate", tag = "0.18.1-tensorrt", digest = "sha256:…" }

[[variants]]
key = "standard"                   # Raspberry Pi, x86 without GPU, anything else that is amd64/arm64
image = { service = "frigate", tag = "0.18.1", digest = "sha256:ae4ee250…" }
```

- **Matching per target device** uses the device type's `family` and board (`app/devices/catalog.py`), `device.architecture`, and reported capabilities. The install preview shows the result, for example "3 devices get the Jetson build, 2 the standard build, 1 can't run it: armv7 (32-bit) isn't supported by Frigate".
- **One artifact per variant in use**, with `device_type_ids` set to the matching types, and **one Deploy per variant** to its share of the targets, all under one hub install. Rollback and update apply to every variant together.
- **A device without a device type** gets the default variant if its architecture fits, with a warning ("Give this device a type to get the best build").
- Variants may only change the image, environment, devices and runtime settings, never the app's identity, ports or form. The catalog check enforces this.
- The same mechanism covers smaller cases: a ChirpStack region default per type, Zigbee2MQTT adapter presets for known HATs, and Home Assistant refusing armv7 (it ships amd64 and arm64 only).

### 3.5 Compatibility, checked before install

For each target device the preview answers `ok` (plus the variant) or a reason:

1. **Architecture and variant:** a variant matches, and its image index has the device's architecture. An armv6 image counts for armv7 devices.
2. **Agent:** `deploy_kinds` contains `docker_compose`, and `deploy_features` contains `compose_secrets` (plus `compose_registry`/`host_access` when needed) and the new `local_bus`. Otherwise: "Update meteorcli on the device".
3. **Host access:** the device type allows the app's devices, binds, host network and privileged mode (the existing `host_access_problem`), for example "Device type Raspberry Pi 4 does not allow /dev/serial/by-id/*. Allow it in the device type's host access settings", with a link for admins.
4. **Ports:** published host ports are free (`_reject_port_conflicts`).
5. **Dependencies:** apps that use the local bus pull in Mosquitto and the Bridge ("Also installs: Mosquitto, MeteorCloud Bridge").
6. **Resources:** free memory and disk when the agent reports them. This is a warning, not a block.

A group install lists every member with its result. Incompatible members are shown and skipped, never silently. Cards say "Works on 3 of your 5 devices".

### 3.6 Web address (URL) for an app

- The manifest declares the app's UI: `web = { service = "homeassistant", port = 8123, label = "Open Home Assistant", login = "app" }`. `login` is `"app"` when the app has its own login. The catalog check refuses `login = "none"` unless `web.default_off = true`.
- The install dialog has **Give it a web address**, on by default for apps with a login. Under the hood that is the existing `EndpointSpec` on the Deploy: hostname `<app>-<public ID>.<apps domain>` (one per device for groups, through `{public_id}`), reached over WireGuard and served with TLS by the platform.
- The install page and the device's Software tab show the URL as an **Open** button.
- **Catch:** a published port listens on every interface of the device, so the UI can also be reached on the site's LAN. v1 relies on the app's login (Home Assistant onboarding, Node-RED admin password, Uptime Kuma, Frigate and InfluxDB auth, Zigbee2MQTT frontend token). PR 10 adds a `${METEORCLOUD_WG_ADDRESS}` the agent fills in, so ports can bind only to the WireGuard address (open question 9).
- Apps whose UI isn't safe on a URL by default (Telegraf has none; the Mosquitto broker isn't a web UI) don't offer one.

### 3.7 Secrets and permissions

- `password` form fields become Deploy secrets (`${NAME}` via `.env.meteorcloud`), never artifact content. Updates reuse them (`secrets_from_deployment_id`).
- Generated secrets (local bus passwords, ChirpStack API secret, Zigbee network key, InfluxDB token) are made on the server with `secrets.token_urlsafe`. The ones a person needs (Node-RED admin, InfluxDB token) are shown once.
- Permissions: `hub.read` for viewers and up, and `hub.install` for developers, operators, admins and owners (install, update, settings, rollback). Uninstall keeps `deployment.uninstall` (owner and admin), because it can delete data. Creating a URL also needs `endpoint.create`, which those roles already have. Group-scoped members only see and install on their groups.
- Audit: `hub.install`, `hub.update`, `hub.configure`, `hub.rollback`, `hub.uninstall`, with app, version, variant, target and changed field names, never values.

## 4. Local broker: how separate apps share it safely

**Recommended: an internal Docker network `meteor-local`, created by the agent, and one login per app.**

- **Agent (PR 2):** when a compose spec has `local_bus: true`, the agent runs `docker network create --internal --label meteorcloud.local-bus=1 meteor-local` if the network is missing, before `compose up`. The control plane renders the network as `external: true`. `--internal` means nothing on it can reach out, and nothing outside can reach in. The agent reports `local_bus` in `deploy_features`.
- **Mosquitto** joins only `meteor-local` with no host ports, so it has no internet and no LAN exposure. Persistence is on, so queued QoS 1 messages survive a restart.
- **Other apps** join `meteor-local`, plus their default network when they need the LAN (the gateway reaching a PLC) or the internet (the Bridge).
- **Logins:** one generated password per org per catalog app that uses the bus (`hub_local_bus_users`). The Mosquitto artifact carries `passwd` (PBKDF2-SHA512 `$7$` hashes, computed in Python) and `acl` as bundle files. Each client gets its own plain password as a Deploy secret. The users are the fixed list of catalog apps, so installing another app doesn't change Mosquitto.
- **ACL:**

```text
user bridge      topic read #        topic write bridge/#
user tbgw        topic readwrite tb/#
user telegraf    topic write telegraf/#
user z2m         topic readwrite zigbee2mqtt/#
user zwave       topic readwrite zwave/#
user chirpstack  topic readwrite application/#   topic readwrite eu868/gateway/#
user nodered     topic read #        topic write nodered/#
user homeassistant topic read #      topic write homeassistant/#
user custom      pattern readwrite custom/%u/#   # user-made logins from the Mosquitto settings
```

- **Optional LAN listener** (off by default): TLS on host port 8883 with its own user, for Wi-Fi sensors and ESP32 boards, with a warning.

Rejected: one stack with every app (one update restarts all, and the token goes to every service); a host port on `127.0.0.1` (bridge-network containers can't reach the host's loopback); host networking for everything (LAN exposure); Mosquitto dynamic security (a live admin credential on the device).

## 5. Data model (migration `0004_hub`)

```text
artifacts                      (existing)
  + hub_app      varchar(63) null    -- catalog slug; hidden from Artifacts when set
  + hub_version  varchar(64) null
  index (organization_id, hub_app)

hub_installs
  id, organization_id, app, name
  target jsonb                  -- {device_ids, group_ids} as picked
  catalog_version varchar(64)
  config jsonb                  -- non-secret form values; secrets only as names
  web jsonb null                -- {enabled, hostname pattern}
  depends_on uuid[]             -- the Mosquitto / Bridge installs it pulled in
  created_by_user_id, created_at, updated_at, uninstalled_at

hub_install_variants            -- one row per variant in use
  install_id fk, variant varchar(32)
  artifact_id fk artifacts, deployment_id fk deployments, previous_deployment_id fk null
  pk (install_id, variant)

hub_local_bus_users
  organization_id, app, sealed_password bytea, created_at, rotated_at
  pk (organization_id, app)
```

Health, the version per device and "update available" are computed from the Deploys, `device_software` and the catalog, never copied. The workload key is `hub-<app>`, so there is one install of an app per device.

## 6. API (`/api/v1/organizations/{org}/hub`)

| Method and path | Does |
| --- | --- |
| `GET /apps` | Catalog: slug, title, summary, icon URL, categories, version, badges (`beta`, `gpl`, `needs_hardware`, `has_web`), `compatible_devices`/`total_devices` |
| `GET /apps/{app}` | Detail: README, versions, variants, architectures, hardware, ports, host access, web UI, license, images and digests, form, dependencies |
| `GET /apps/{app}/icon` | Icon |
| `POST /apps/{app}/preview` | `{target, config?}` → per device `ok` + variant, or `reason`; dependencies; URL hostnames. Saves nothing |
| `POST /installs` | `{app, version?, target, config, secrets, web?, rollout?}` → renders, creates artifact(s) and Deploy(s) (dependencies first) |
| `GET /installs` | Installed apps: app, target, version, variants, health counts, URL, `update_available` |
| `GET /installs/{id}` | Per-device variant, version, health, URL; Deploy history; non-secret config |
| `POST /installs/{id}/update` | `{version?, config?, secrets?, web?}` → new artifact version(s) and Deploy(s) |
| `POST /installs/{id}/rollback` | Rolls back every variant's Deploy |
| `POST /installs/{id}/uninstall` | `deployment.uninstall`; `{remove_data}`; dependencies stay while used; the URL is removed |
| `GET /installs/{id}/uninstall-preview` | Devices and volumes |

Errors: `incompatible_target` (with reasons), `invalid_config` (field errors), `dependency_missing`, `app_not_found`, `version_not_found`, `no_variant` (none fits).

## 7. Manifest example (`thingsboard-gateway/app.toml`)

```toml
schema = 1
slug = "thingsboard-gateway"
title = "ThingsBoard IoT Gateway"
summary = "Read Modbus, OPC UA, BACnet, CAN and more, and send it to MeteorCloud."
categories = ["connectivity", "industrial"]
version = "3.8.6-1"
maturity = "beta"
license = { spdx = "Apache-2.0", file = "LICENSE.md", notes = "Bundles LGPL-3.0 Python libraries (asyncua, python-can), unmodified." }
homepage = "https://thingsboard.io/docs/iot-gateway/"
architectures = ["amd64", "arm64", "armv7"]
requires = { agent_features = ["local_bus", "compose_secrets"], memory_mb = 256, disk_mb = 500 }
uses_local_bus = { user = "tbgw" }
data = { sends_to_meteorcloud = true, via = "meteor-bridge", profile = "thingsboard-gateway" }
upstream = { registry = "docker.io", repository = "thingsboard/tb-gateway", tag_pattern = '^\d+\.\d+\.\d+$', track = "minor", notes = "https://github.com/thingsboard/thingsboard-gateway/releases" }

[[form]]
name = "connector"
label = "Protocol"
type = "select"
options = [{ value = "modbus", label = "Modbus TCP" }, { value = "opcua", label = "OPC UA" }]
default = "modbus"

[[form]]
name = "modbus_host"
label = "PLC address"
type = "string"
pattern = '^[A-Za-z0-9.-]{1,253}$'
required = true
show_if = { connector = "modbus" }

[[form]]
name = "modbus_registers"
label = "Registers to read"
type = "table"
columns = [
  { name = "tag", type = "string", label = "Name" },
  { name = "address", type = "integer", label = "Address" },
  { name = "type", type = "select", options = ["16int", "32float", "bits"] },
  { name = "scale", type = "number", default = 1 },
]
show_if = { connector = "modbus" }

[[form]]
name = "poll_seconds"
label = "Read every (seconds)"
type = "integer"
default = 10
min = 1
max = 3600

[[form]]
name = "opcua_password"
label = "OPC UA password"
type = "password"
show_if = { connector = "opcua" }

[stack]
project_name = "hub-thingsboard-gateway"
local_bus = true
health_check = { timeout_seconds = 180, stable_seconds = 30, rollback = true }

[[stack.services]]
name = "gateway"
image = "thingsboard/tb-gateway:3.8.6"
image_digest = "sha256:c65e4df3024f70218b258e1474748bee753365b1e3741ef162df988f0fe7f753"
environment = { TB_GW_HOST = "mosquitto", TB_GW_PORT = "1883", TB_GW_SECURITY_TYPE = "usernamePassword", TB_GW_USERNAME = "tbgw" }
secret_env = ["TB_GW_PASSWORD"]
networks = ["meteor-local", "default"]
files = ["./files/tb_gateway.json:/thingsboard_gateway/config/tb_gateway.json",
         "./files/${connector}.json:/thingsboard_gateway/config/${connector}.json"]
volumes = ["tb-logs:/thingsboard_gateway/logs"]
resources = { memory_mb = 256 }
```

An app with a UI adds `web = { service = "…", port = …, label = "…", login = "app" }` and publishes that port. An app with boards that need different builds adds `[[variants]]` (section 3.4). `[stack]` is validated with the existing `DockerComposeSpec`; hub-only keys are removed before that. The ThingsBoard gateway expects a ThingsBoard server, so we point it at the local Mosquitto, and the Bridge reads its gateway topics (`v1/gateway/telemetry`, `connect`, `attributes`). PR 1 checks that 3.8.6 runs with remote configuration off and no server answers. If it doesn't, the Bridge answers the few requests itself.

## 8. Data path: Bridge to MeteorCloud

| | (a) Data API over HTTPS (**recommended**) | (b) Cloud MQTT, `devices/<id>/events` → device-ingest → NATS |
| --- | --- | --- |
| Identity | Device-scoped app token the agent mints and rotates for the Bridge | The agent's own MQTT login, shared with a container |
| Default Mosquitto | Works | Device logins work, but `app_` logins are refused (EMQX only) |
| Answer per message | `stored`/`accepted`/`duplicate`/`rejected`, so the spool knows what to delete | None. Bad data is dropped silently |
| Where data lands | App streams `things.*`, stored, then `app.v1` for rules | Mixed into `meteor.device.events`, and device-ingest would need a mapping per protocol |
| Permissions, rate limits | Per application | Per device topic |
| Offline backlog | 500 per request, gzip | One message per publish |

**Recommendation: (a)**, with `DATAPLANE_APP_EVENTS_NATS` and `RULES_APP_EVENTS` **on by default whenever NATS is enabled** (Compose, Helm, Ansible). Devices never connect to NATS.

**Bridge** (`src/device-plane/bridge/`, Go, its own `go.mod`, standard library + `eclipse/paho.golang`, data API calls via `sdk/go`; image `ghcr.io/meteor-edge/meteor-bridge`, multi-arch, Apache-2.0):
- **Profiles** (Go file plus test data each): `thingsboard-gateway`, `telegraf`, `zigbee2mqtt`, `zwave-js-ui`, `chirpstack`, `node-red`, `home-assistant` (MQTT statestream), and `generic-json` (declarative: topic pattern, thing id, values, time paths). A new JSON source usually needs only a `generic-json` mapping and test files.
- **Local subscription:** MQTT 5, QoS 1, persistent session (one-day expiry). A message is acked only after it is written to the spool.
- **Spool:** append-only segment files on a volume, `fsync` per batch, a checkpoint of what the cloud confirmed, a cap of 512 MB or 30 days (the data API's window), oldest dropped and counted when full, and a torn tail cut after power loss.
- **Upload:** oldest first, 500 per batch. Confirmed results advance the checkpoint, `rejected` goes to a dead-letter file, 429/503 back off, and 401 re-reads the rotated token file.
- **No duplicates:** a stable `id` is set before spooling, from the source's id (ChirpStack `deduplicationId`, ThingsBoard `ts` and device) or `sha256(thing key | source time | values)`. Timeless sources also get a 120-second `(topic, payload hash)` filter. Retries reuse ids, and the data API answers `duplicate`.
- **Status:** `bridge.status` every 60 s, and `/healthz` for the compose health check.

## 9. Thing message format (`meteor.thing/v1`)

```json
{
  "id": "zb-6c1f0a9e3b2d4c5e8f7a1b2c3d4e5f60718293a4",
  "kind": "telemetry",
  "stream": "things.zigbee.0x00158d0001a2b3c4",
  "time": "2026-12-23T09:41:07.120Z",
  "data": {
    "schema": "meteor.thing/v1",
    "thing": { "key": "zigbee:0x00158d0001a2b3c4", "protocol": "zigbee", "source": "zigbee2mqtt",
               "name": "kitchen-temp", "model": "WSDCGQ11LM" },
    "values": { "temperature_c": 21.4, "humidity_pct": 48.2, "battery_pct": 87 },
    "units": { "temperature_c": "Cel", "humidity_pct": "%RH", "battery_pct": "%" },
    "quality": "good",
    "link": { "rssi_dbm": -71, "lqi": 120 },
    "raw": null
  }
}
```

- `kind`: `telemetry` for values, `event` for things that happen (button press, join, alarm, `thing.discovered`, `thing.offline`).
- **One stream per thing:** `things.<protocol>.<id>` (lowercase, anything outside `[a-z0-9_-]` becomes `-`, hashed past 62 characters). Charts, CSV export and rules (`source.streams`) then work per sensor with no cloud change. Catch: `app-streams` lists only 20 streams, which PR 22 lifts.
- **Commands later:** reserved `kind: "command"` through the data API's commands (`thing.write`, payload `{"thing": {"key": …}, "values": {"state": "ON"}}`). Profiles map it to `zigbee2mqtt/<name>/set`, `v1/gateway/rpc` or a ChirpStack downlink. Not built in v1.

**How sensors behind a gateway are identified**

| Protocol | Thing key | Unique where |
| --- | --- | --- |
| Zigbee | `zigbee:<IEEE address>` | Worldwide |
| Z-Wave | `zwave:<home id>-<node id>` | This Z-Wave network |
| LoRaWAN | `lorawan:<DevEUI>` | Worldwide |
| Modbus | `modbus:<connection name>/<unit id>` | This gateway |
| OPC UA | `opcua:<server name>/<node id>` | This gateway |
| Home Assistant | `ha:<entity id>` | This Home Assistant |
| Node-RED / generic | set by the flow or mapping, prefixed with the protocol | This gateway |

The cloud identity is `(organization, gateway device_id, thing key)`. The organization and the gateway come from the token, never from the payload.

## 10. Console pages

- **Sidebar:** Software → **MeteorHub** (first item, above Artifacts), visible with `hub.read`.
- **MeteorHub** (`/organizations/:org/hub`): search, categories (Connectivity, Industrial, Smart home, Automation, Data, Cameras & AI, Monitoring, Broker), cards with icon, title, summary, badges (Beta, GPL, Needs USB stick, Has web page) and "Works on N of M devices". Tab **Installed**.
- **App detail** (`/hub/:app`): README, version and what changed, builds per device type ("Jetson: TensorRT build · Raspberry Pi: standard build"), what it needs (architectures, hardware, ports, host access, memory), where its data goes, web page, license, images and digests (folded), **Install**.
- **Install dialog**: 1 *Where*: devices or group, each with OK + variant or the reason, plus a host access link for admins. 2 *Settings*: the form, plus **Give it a web address**. 3 *Review*: what will be installed (dependencies, variants), permissions in plain words, a GPL note when needed, URLs. Install leads to the install page.
- **Installed** tab: app, where, version, health, URL (**Open**), **Update available**, actions (Update, Settings, Roll back, Uninstall).
- **Install page** (`/hub/installs/:id`): per-device variant, version, health and URL; Deploy progress (reuses `components/deployments`); Settings; history; Uninstall.
- **Device page:** hub apps in the Software tab with a MeteorHub badge and an Open button; thing streams in the App data tab.
- **Artifacts:** hub artifacts are hidden; a note points to MeteorHub.

## 11. Initial apps (all preloaded)

| App | Image (newest stable, 2026-12-23) | Platforms | Variants | Web page | Data to MeteorCloud | Notes |
| --- | --- | --- | --- | --- | --- | --- |
| **Mosquitto** (local bus) | `eclipse-mosquitto:2.1.4-alpine` `sha256:fa12172a…` | amd64, arm64, armv6 (also runs on armv7) | – | – | – | Added automatically as a dependency |
| **MeteorCloud Bridge** | `ghcr.io/meteor-edge/meteor-bridge` (ours) | amd64, arm64, armv7 | – | – | sends | Added automatically |
| **ThingsBoard IoT Gateway** | `thingsboard/tb-gateway:3.8.6` `sha256:c65e4df3…` | amd64, arm64, armv7 | – | – | yes | Modbus, OPC UA, BACnet, CAN, … Milestone 1 app |
| **Node-RED** | `nodered/node-red:5.0.12` `sha256:00fffe22…` | amd64, arm64 | – | yes (admin login) | yes | Ready flow "Send to MeteorCloud" |
| **ChirpStack (LoRaWAN)** | `chirpstack/chirpstack:4.20.2` `sha256:8dc272e1…`, `chirpstack-gateway-bridge:4.1.2` `sha256:cc820a19…`, `valkey/valkey:9.2.2-alpine` `sha256:63acba13…`, `postgres` | amd64, arm64, armv7 | region presets per type | yes (login) | yes | UDP 1700 on the LAN for gateways; Valkey, never `redis:7-alpine` |
| **Zigbee2MQTT** | `koenkk/zigbee2mqtt:2.14.4` `sha256:c8148d9f…` | amd64, arm64, armv6, armv7 | adapter presets | optional (auth token) | yes | GPL-3.0, unmodified, own container, optional; needs a USB coordinator |
| **Home Assistant** | `ghcr.io/home-assistant/home-assistant:2026.12.3` `sha256:fa89e5dd…` | amd64, arm64 | – | yes (onboarding login) | optional (statestream) | Bridged network by default; "network discovery" needs host network (device type must allow it); no 32-bit boards |
| **Z-Wave JS UI** | `zwavejs/zwave-js-ui:11.28.1` `sha256:3cb6d586…` | amd64, arm64, armv6, armv7 | – | yes (auth on) | yes | Needs a Z-Wave USB stick |
| **Telegraf** | `telegraf:1.41.0` `sha256:ee9a722c…` | amd64, arm64, armv7 | – | – | yes | Modbus, OPC UA, SNMP, system metrics → local bus |
| **InfluxDB 3 Core** | `influxdb:3.12.4-core` | amd64, arm64 | – | yes (token) | – | Local history on the device for offline sites |
| **Frigate** (cameras + AI) | `ghcr.io/blakeblackshear/frigate:0.18.1` `sha256:ae4ee250…` | amd64, arm64 | Jetson `-tensorrt-jp6`, x86+NVIDIA `-tensorrt`, Rockchip `-rk`, AMD `-rocm`, standard | yes (auth on) | events (detections) | Shows the variant feature; camera URLs in the form are secrets |
| **Uptime Kuma** | `louislam/uptime-kuma:2.5.13` `sha256:d4cc60d8…` | amd64, arm64, armv7 | – | yes (login) | optional | Watches local machines and services from the site |

**Not added, and why:**
- Grafana: AGPL-3.0. AGENTS.md allows it only as an optional localhost ops tool.
- Portainer: needs the Docker socket and would fight the agent over containers.
- EMQX newer than 5.8.6: BSL.
- Redis newer than 7.2: RSAL/SSPL.
- MinIO: AGPL.
- ESPHome: it compiles firmware on the device, and its runtime is partly GPL-3.0. A later candidate.
- NanoMQ: we already have one local broker.

## 12. License table (license-check)

**LICENSING RISK**

| Component | Version | License | Production OK | Risk | Action |
| --- | --- | --- | --- | --- | --- |
| Eclipse Mosquitto | 2.1.4-alpine | [EPL-2.0 OR EDL-1.0](https://github.com/eclipse-mosquitto/mosquitto/blob/master/LICENSE.txt) | **Yes** | Unmodified | Add device row to `docs/licensing.md` |
| ThingsBoard IoT Gateway | 3.8.6 | [Apache-2.0](https://github.com/thingsboard/thingsboard-gateway) (bundles LGPL-3.0 `asyncua`, `python-can`) | **Yes, with limits** | LGPL libraries inside the upstream image | Keep the image unmodified; add row |
| Node-RED | 5.0.12 | [Apache-2.0](https://www.npmjs.com/package/node-red) | **Yes** | Nodes users add carry their own licenses | Say so on the detail page; add row |
| ChirpStack + Gateway Bridge | 4.20.2 / 4.1.2 | [MIT](https://www.chirpstack.io/) | **Yes** | – | Add row |
| Valkey | 9.2.2 | [BSD-3-Clause](https://valkey.io/) | **Yes** | – | Add row |
| PostgreSQL | pin in its PR | PostgreSQL License | **Yes** | – | Add device use |
| Zigbee2MQTT | 2.14.4 | [GPL-3.0](https://www.npmjs.com/package/zigbee2mqtt) | **Yes, with limits** | Copyleft; fine as an optional, unmodified, separate container with a source link | Approved in your brief; GPL note on install; add row |
| Home Assistant | 2026.12.3 | [Apache-2.0](https://github.com/home-assistant/core) | **Yes** | Integrations pull their own Python packages at runtime (various licenses, upstream's choice) | Add row |
| Z-Wave JS UI | 11.28.1 | [MIT](https://github.com/zwave-js/zwave-js-ui) | **Yes** | – | Add row |
| Telegraf | 1.41.0 | [MIT](https://github.com/influxdata/telegraf) | **Yes** | – | Add row |
| InfluxDB 3 Core | 3.12.4 | [MIT OR Apache-2.0](https://github.com/influxdata/influxdb) | **Yes** | Enterprise features are separate and not used | Add row |
| Frigate | 0.18.1 | [MIT](https://github.com/blakeblackshear/frigate) | **Yes, with limits** | The upstream image bundles ffmpeg and detector runtimes (TensorRT, Rockchip) under their own licenses, used unmodified | Note it on the detail page; add row |
| Uptime Kuma | 2.5.13 | [MIT](https://github.com/louislam/uptime-kuma) | **Yes** | – | Add row |
| MeteorCloud Bridge (ours) | new | Apache-2.0 + `paho.golang` (EPL-2.0/EDL-1.0, already approved) | **Yes** | – | Add row |
| Test only: `pymodbus` | 3.16.3 | BSD-3-Clause | **Yes** | Never shipped | Add test row |
| Test only: OPC PLC simulator | pin in PR 20 | believed MIT, **not verified** | Test only | Unverified | Check the LICENSE at the tag, or use `asyncua` (LGPL-3.0, test only) |
| Test only: LoRaWAN simulator | pin in PR 14 | `chirpstack-simulator` MIT (low maintenance) | Test only | May be stale | Or our own small Semtech UDP sender |

No default needs a commercial license. The "with limits" rows are all upstream images used unmodified.

## 13. Security risks

| Risk | Mitigation |
| --- | --- |
| One app reads another's data or the cloud token | Each app is its own compose project; only the Bridge has the `mca_` token; per-app bus users with ACLs |
| Local broker reachable from the LAN | `meteor-local` is `--internal`; Mosquitto has no host ports; the optional TLS LAN listener is off by default |
| App web UIs reachable on the LAN as well as the URL | Only apps with their own login get a URL by default; PR 10 binds ports to the WireGuard address |
| URL guessed | The public ID isn't secret: every app with `web` must have a login (catalog check) |
| Home Assistant with host network | Off by default; needs the device type's host network permission; shown before install |
| Org-wide bus passwords leak from one device | Usable only on another device's internal network; rotation through the Mosquitto settings |
| Upstream image swapped | Pinned by index digest; the weekly check and the update PRs re-verify; the agent pulls by digest |
| An update PR brings a breaking upstream release | Major versions labelled `needs-review`; the e2e test runs on every update PR; devices change only when someone clicks Update; rollback |
| Docker Hub limits or outage | Documented; mirror to the org registry later (PR 23) |
| USB devices and host access | Declared, shown, blocked unless the device type allows it; no privileged hub apps in v1 (catalog check) |
| Secrets in config files or logs | Only as Deploy secrets; templates refuse `password` fields; audit records names only |
| Malicious payloads | Bridge validates, dead-letters, never stops uploading; data API limits |
| GPL obligations | Unmodified official images, separate containers, source links, `NOTICE.md` |
| Uninstall deletes data | Owner/admin only, with a preview; data kept unless asked |

## 14. Test plan

### 14.1 Catalog checks (CI on every catalog change)
- `pytest tests/test_hub_catalog.py` checks every app:
  - `app.toml` parses, and the slug matches the folder.
  - `[stack]` passes `DockerComposeSpec`.
  - Every image and variant has a 64-hex digest.
  - The license SPDX id and `LICENSE.md` are there, and the icon is an SVG under 50 KB.
  - Templates use only form fields, and never a `password` field.
  - No `privileged`, and no Redis image other than `7.2*`.
  - ACL users match `uses_local_bus`.
  - `web` apps have a login, unless they are off by default.
  - Variants change only what's allowed, and the last one is the default.
  - `test/sample-config.toml` renders.
- `scripts/hub/check-images.py` (stdlib, registry v2 API, anonymous tokens): every digest exists, its index has **arm64 and amd64** plus every listed architecture, and each variant's tag exists. It runs on catalog changes and weekly.

### 14.2 Unit and golden tests
- Control plane:
  - the same input renders the same `stack.zip` bytes;
  - each variant picks the right build per device type and family, including devices with no type;
  - compatibility reasons are right;
  - secrets never reach artifacts or the audit log;
  - roles get the right permissions;
  - dependencies are installed with the app;
  - URLs are created;
  - update, rollback and uninstall cover every variant;
  - the Artifacts list hides hub rows.
- Bridge:
  - golden cases per profile in `src/device-plane/bridge/testdata/<protocol>/<case>/{input.jsonl,want.jsonl}`, so a real device later only adds a case folder;
  - fuzzing;
  - spool crash cases (killed mid-write, truncated segment, full disk);
  - upload answers (stored, duplicate, rejected, 429, 503, and 401 with a rotated token).
- Agent: the `local_bus` network is created once, `external: true` works, and the contract suite is updated.
- Update script: run against recorded registry answers (fixtures) to check tag selection, the major-version flag and history moves.

### 14.3 End to end in CI (`.github/workflows/hub-e2e.yml`, `make hub-e2e`)

```text
GitHub runner (Docker)
 ├─ cloud: postgres, control-plane, data-api (ClickHouse, APP_EVENTS_NATS on), nats, clickhouse,
 │         rule-processor (RULES_APP_EVENTS on), cloud mosquitto, WireGuard gateway + endpoint proxy (dev profiles)
 ├─ device: Debian 12 + systemd + Docker-in-Docker + real meteorcli from this commit (agent-go-install-test harness),
 │          enrolled with a registration token, device type "Raspberry Pi 4" (or "x86 PC") set by the test
 └─ field: pymodbus simulator on the device's LAN network
pytest:
 1 GET /hub/apps lists every initial app on a fresh stack (no seed step)
 2 POST /hub/installs thingsboard-gateway (pulls mosquitto + bridge); wait until healthy
 3 NATS: app.v1.<org>.<device> has things.modbus.boiler-plc-1
 4 ClickHouse rows; data API query; console app-streams endpoint
 5 rule temperature_c > 80; flip the simulator register; alert fires
 6 install uptime-kuma with a web address; GET the URL through the endpoint proxy answers its login page
 7 preview frigate for the device under two device types: variant "standard" vs "x86-nvidia" (no GPU, so not chosen)
```

Images are cached between runs (keyed on catalog digests) to stay under Docker Hub limits. The job runs on PRs that touch `app/hub`, the catalog, the Bridge or the agent's compose runtime, on every `hub-update` PR (for that app), and nightly. Target: under 20 minutes.

### 14.4 Failure tests (same harness)

| Case | Expect |
| --- | --- |
| No internet on the device for 10 min | Spool grows; afterwards every reading arrives once |
| Local broker restart | Clients reconnect; QoS 1 kept; no duplicates |
| NATS down | Data API outboxes; the rule fires after restart |
| Data API down | Spool drains afterwards; `duplicate` for retried batches |
| Device reboot | Apps return; spool and checkpoint survive |
| Bad config (wrong PLC address) | Healthy deploy, the Bridge reports no data, a settings change fixes it; a config that breaks start-up rolls back |
| Failed update | A test catalog version whose health check never passes rolls back |
| Duplicates | Replayed batch and crash before checkpoint: one row per id |
| Broken messages | Invalid JSON, 200 KB payloads, unknown topics: dead-lettered, Bridge keeps running |
| Clock 40 days behind | `invalid_timestamp`, counted, not retried forever |
| Upstream image removed | The weekly image check fails and opens an issue; existing installs keep running |

### 14.5 Protocols without hardware

| Protocol | In CI | Recorded test files |
| --- | --- | --- |
| Modbus TCP | `pymodbus` simulator | `testdata/modbus/*` |
| OPC UA | OPC PLC simulator or `asyncua` server | `testdata/opcua/*` |
| LoRaWAN | ChirpStack + gateway bridge + simulated Semtech UDP gateway | `testdata/chirpstack/*` |
| Zigbee | Replay recorded Zigbee2MQTT messages into the local bus (Zigbee2MQTT itself only checked to start without a stick) | `testdata/zigbee2mqtt/*` |
| Z-Wave | Replay recorded Z-Wave JS UI MQTT messages | `testdata/zwave/*` |
| Home Assistant | Start it with a demo integration and MQTT statestream | `testdata/home-assistant/*` |
| Cameras (Frigate) | An RTSP test stream from a recorded clip (ffmpeg in a test container) | `testdata/frigate/*` (events) |

### 14.6 Unproven until real hardware (apps stay **beta**)

- **ThingsBoard gateway:**
  - a real PLC or meter over Modbus TCP;
  - Modbus RTU through a USB RS-485 adapter;
  - 24 hours on a Pi 4 without memory growth;
  - unplugging the PLC.
- **OPC UA:** a real server with Sign/SignAndEncrypt and a user login.
- **Zigbee2MQTT and Z-Wave JS UI:**
  - pairing with a real stick, with the `by-id` path stable across reboots;
  - 50 devices;
  - unplugging and replugging the stick;
  - Pi USB power.
- **ChirpStack:**
  - a real LoRaWAN gateway on the LAN;
  - OTAA join;
  - a real codec;
  - region settings.
- **Home Assistant:**
  - onboarding through the URL;
  - discovery with host network;
  - Bluetooth on a Pi.
- **Frigate:**
  - a Jetson with the TensorRT build;
  - a Pi 5 with a Hailo or Coral detector;
  - a real RTSP camera.
- **Node-RED, Uptime Kuma, InfluxDB:** a URL login through the endpoint proxy on a real domain.
- **Every app:**
  - 32-bit boards;
  - an 8 GB card;
  - power loss during a spool write;
  - a week offline.

Each app's README has its checklist. `maturity = "beta"` is removed only in a PR that records who tested what on which board (`pi-agent-test` covers the agent side).

## 15. PR plan (each under 100 changed files, with tests)

**Milestone 1: one complete slice** (MeteorHub page, ThingsBoard gateway, simulated Modbus device, data in NATS and the console)

1. **Bridge core and thing format.** `src/device-plane/bridge/` (profiles `thingsboard-gateway`, `generic-json`; spool; uploader via `sdk/go`; health; status); golden files; fuzz and crash tests; thing format in `contracts/data-plane-v1.md`; image in `images.yml`; `make bridge-test`; license row. Checks that TB gateway 3.8.6 runs against plain Mosquitto.
2. **Agent: shared local network.** `local_bus`, the `meteor-local` internal network, `deploy_features: local_bus`, the contract suite, `docs/meteorcli.md`. Released as the next `agent-v` patch.
3. **Catalog format and the first entries.** `app/hub/catalog.py` (TOML, models, renderer, variants model), entries `mosquitto`, `meteor-bridge`, `thingsboard-gateway`; `tests/test_hub_catalog.py`; `scripts/hub/check-images.py` and its CI job; license rows.
4. **Hub API and install.** Migration `0004_hub`, `app/hub/{router,service,schemas}.py`, compatibility, dependencies, the `edge-bridge` application created automatically, secrets, `hub.read`/`hub.install`, audit, hiding hub artifacts; app events to NATS on by default with NATS (Compose, Helm, Ansible).
5. **Console: MeteorHub.** Sidebar, catalog page, detail page, install dialog, Installed tab (status).
6. **MeteorHub e2e in CI.** `hub-e2e.yml`, the device container with real meteorcli and DinD, the pymodbus simulator, steps 1-5 of 14.3; `docs/development.md`. **Milestone 1 done.**

**Milestone 2: lifecycle, URLs, device types, latest versions**

7. **Update, settings, rollback, uninstall** (API and console, Update available, dependency counts, bus password rotation).
8. **Failure test suite** (14.4, nightly, with a fast subset on PRs).
9. **Automatic update PRs** (`[upstream]` blocks, `scripts/hub/update-catalog.py`, `hub-update.yml`, fixtures).
10. **Web addresses** (`web` in the manifest, the "Give it a web address" toggle, Open buttons, e2e step 6; agent `${METEORCLOUD_WG_ADDRESS}` for WireGuard-only port binding).
11. **Device type variants** (matching by family, board, architecture and capabilities; one artifact and Deploy per variant; preview text; e2e step 7).

**Milestone 3: fill the hub** (each PR: catalog entry, form, templates, Bridge profile where data flows, fixtures, license row, hardware checklist)

12. Node-RED (MeteorCloud flow, admin password, URL).
13. Zigbee2MQTT (GPL note, serial host access, network key, profile, replay tests).
14. ChirpStack (Postgres, Valkey, gateway bridge, region presets, LoRaWAN simulator, Valkey check).
15. Home Assistant (bridged by default, optional host network, statestream profile, onboarding over the URL).
16. Z-Wave JS UI (profile, replay tests).
17. Telegraf and InfluxDB 3 Core (Modbus/SNMP inputs to the local bus; local history).
18. Frigate (variants for Jetson, NVIDIA, Rockchip, AMD and standard; detection events; RTSP test stream).
19. Uptime Kuma (URL; optional status events).
20. OPC UA through the ThingsBoard gateway (OPC UA simulator, fixtures).

**Milestone 4: polish**

21. **Hardware picker:** the agent reports `/dev/serial/by-id/*` and cameras; the form shows dropdowns.
22. **Things in the console:** lift the 20-stream cap for `things.*`; add a thing list and filter.
23. **Image mirror (optional):** copy hub images into the org registry (rate limits, air-gapped sites).

Order: 1 and 2 are independent. 3 needs 1's image. 4 needs 2 and 3. 5 needs 4. 6 needs 1-5. 7-11 follow 6. Milestone 3 PRs need 7, and 18 also needs 11. Apps without a data profile (Uptime Kuma, InfluxDB) can be listed as soon as PR 10 lands.

## 16. Docs to update

- **New `docs/fleet/meteorhub.md`:** browse, install, URL, builds per device type, settings, update, rollback, uninstall, compatibility reasons, local bus, what beta means, and the update PR flow. Link it from `docs/README.md`.
- **`docs/fleet/artifacts.md`:** hub artifacts are hidden from the Artifacts list.
- **`docs/fleet/endpoints.md`:** URLs for hub apps.
- **`docs/fleet/device-types.md`:** host access for USB sticks and host network, and how families pick builds.
- **`contracts/data-plane-v1.md`:** the thing message format, stream naming, and `thing.write`.
- **`contracts/device-agent-v1.md` and `docs/meteorcli.md`:** `local_bus` and `${METEORCLOUD_WG_ADDRESS}`.
- **`docs/data-plane/jetstream.md` and `docs/rules.md`:** app events on by default with NATS, and a rule on a thing stream.
- **`docs/licensing.md`:** the rows from section 12.
- **`docs/development.md`:**
  - `make hub-e2e`;
  - adding a hub app or a protocol profile;
  - the update PRs.
- **New `src/device-plane/bridge/README.md`:** also add a row to the `AGENTS.md` table.

## 17. Open questions (with recommendations)

1. **Name.** Recommend **MeteorHub** (console label, docs) with `hub` in code and API paths. "Meteor Apps" is the alternative.
2. **Local bus passwords per org or per device?** Recommend per org in v1.
3. **One stream per thing or one fixed stream?** Recommend one per thing; lift the 20-stream cap in PR 22.
4. **App events to NATS on by default?** Recommend yes whenever NATS is enabled.
5. **Auto-merge minor update PRs when the e2e test passes?** Recommend no at first: review each PR (one click). Revisit after a month of green runs.
6. **Auto-update installed apps on devices?** Recommend no in v1: show Update available and let the user click. Later, an opt-in policy per install using phased rollout.
7. **Docker Hub pulls or a mirror?** Recommend direct pulls by digest in v1, and the mirror in PR 23.
8. **Who may install?** Recommend developer and operator (`hub.install`); uninstall stays owner/admin.
9. **App UIs reachable on the LAN too?** Recommend accepting it in v1 for apps with their own login, then binding to the WireGuard address in PR 10.
10. **Home Assistant network mode?** Recommend bridged by default, with host network opt-in where the device type allows it.
11. **Catalog updates for self-hosted customers between releases?** Recommend no: the catalog ships with the control plane. A signed remote catalog feed comes later (#232).
12. **Group installs following new devices?** Recommend no in v1; revisit with group desired state (#225).
13. **When does beta end?** Recommend: after the app's hardware checklist passes on one real board, recorded in the PR that removes the flag.
14. **More apps later?** Candidates: ESPHome (GPL parts, compiles firmware), Matter server (`matterjs-server`, Apache-2.0), EdgeX (Apache-2.0, heavy), Eclipse Kuksa (vehicles). Recommend adding them only when a customer asks.
