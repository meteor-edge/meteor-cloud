# Architecture

MeteorCloud is modular. Planes do not import each other’s internals; they talk over HTTP, MQTT, and configuration. Product-level overview: [Concepts](concepts.md). Agent and contributor rules: [AGENTS.md](../AGENTS.md), [CONTRIBUTING.md](../CONTRIBUTING.md).

## What is (and is not) split

| Kind | What | In this product |
| --- | --- | --- |
| **Git repository** | Where source is edited | One repo (`meteor-cloud`) |
| **Code / module** | Folders and packages | `console/`, `src/control-plane/` (`app`), `src/data-plane/` (Go), `src/device-plane/agent-go/` (`meteorcli`, Go), `src/device-plane/gateway/` |
| **Deployable service** | What Compose/Helm start | API, console, optional data-plane + MQTT broker, optional VPN on the **host** |
| **Published artifact** | What a machine downloads | Container images; `meteorcli` GitHub Release (`agent-v*`) |

VPN, MQTT, Redis, and MinIO are **optional**. They are off unless that install enables them. Device types in the API are catalog rows ([Device types](fleet/device-types.md)), not extra code trees.

## Rules

1. The control plane remains Python.
2. Data-plane and device-plane implementations may use other languages. The device agent is Go, in `src/device-plane/agent-go/` ([meteorcli](meteorcli.md), [internals](meteorcli-go.md)).
3. Planes must not import one another’s private Python packages (`app`).
4. Cross-plane traffic uses documented HTTP/MQTT contracts ([`contracts/mqtt-http.md`](../contracts/mqtt-http.md), control-plane `/internal/*`). The device agent speaks [`contracts/device-agent-v1.md`](../contracts/device-agent-v1.md), checked by JSON Schemas on both sides.
5. PostgreSQL is the control-plane database. Other stores stay behind existing ports.
6. Deployment infrastructure stays under `deploy/` and `infrastructure/`, not domain modules.
7. VPN is an optional deploy capability (Compose + Ansible). It is not a reason to split the repo.
8. The console keeps same-origin API access in production (`window.location.origin`). Locally it uses `VITE_API_BASE_URL`.
9. The device agent must be installable without cloning this repository. Every merge to `master` that changes the agent is released by CI (tag `agent-v<version>`, patch + 1; [`src/device-plane/agent-go/VERSION`](../src/device-plane/agent-go/VERSION) is the minimum, bumped for a new minor or major version). Devices: `curl` `install-meteorcli.sh` from GitHub Releases. From a checkout: `make agent-dist`, then run the installer from `src/device-plane/agent-go/dist`.
10. Device types are configuration, not automatically separate codebases.

`make check-plane-imports` enforces rule 3 on `src/`.

## Request and data flows

```mermaid
flowchart LR
  browser[Operator browser]
  console[console]
  api[control-plane]
  pg[PostgreSQL]
  dp[data-plane]
  emqx[MQTT broker optional]
  agent[meteorcli]
  gw[connectivity_agent]
  wg[wg0 optional]

  browser --> console
  console -->|"HTTP same origin"| api
  api --> pg
  agent -->|"HTTPS enroll heartbeat"| api
  agent -->|"MQTT"| emqx
  emqx --> dp
  dp -->|"POST /internal/mqtt/ingest"| api
  api -->|"POST /v1/publish"| dp
  dp --> emqx
  gw -->|"GET /internal/connectivity/peers"| api
  gw --> wg
  api -->|"SSH over 10.8.0.0/16"| agent
```

The WireGuard gateway and browser SSH exist only when VPN / `SHELL_PROVIDER=ssh_gateway` is on. MQTT and the data plane exist only when MQTT is enabled.

## Three planes

| Plane | Deployable unit | Compose |
| --- | --- | --- |
| Control plane | Identity, tenancy, devices, audit, MQTT policy, ingest, operator API | `deploy/compose/control-plane.yml` |
| Data plane | MQTT forwarder (broker client, publish/watch, ingest forward), application data API | `deploy/compose/data-plane.yml` |
| Device plane | `meteorcli` on the edge device | not a Compose service |

Operator **console**: Vite/React in `console/` — browser → control-plane API only. See [Console](console.md).

**Gateway** (host, not a container): [`src/device-plane/gateway/connectivity_agent.py`](../src/device-plane/gateway/connectivity_agent.py) polls `/internal/connectivity/peers` with `CONNECTIVITY_INTERNAL_TOKEN` and applies `wg set`. Device WireGuard private keys never leave the device.

```text
┌─────────────────┐     ┌─────────────────┐     ┌──────────────────────┐
│  Device plane   │     │   Data plane    │     │   Control plane      │
│  (meteorcli)    │     │ (MQTT forwarder)│     │  (API + Postgres)    │
└────────┬────────┘     └────────┬────────┘     └──────────┬───────────┘
         │                       │                         │
         │  HTTPS enroll /       │                         │
         │  heartbeat            ├────────────────────────►│
         │────────────────────────────────────────────────►│
         │                       │                         │
         │  MQTT ──► EMQX ──────►│  HTTP ingest ──────────►│
         │◄── commands ◄─ EMQX ◄─│◄── HTTP publish ────────│
```

## Deployment paths

Same images and settings, two installers:

| Path | Where | Files |
|------|-------|-------|
| Docker Compose + Ansible | One VM, EC2, or on-prem server | `deploy/compose/`, `deploy/ansible/` |
| Kubernetes + Helm | An existing cluster (MeteorCloud does not provision clusters) | `deploy/kubernetes/helm/meteorcloud/` |

On a VM you already have, `make up` runs the Ansible path on that host. To create a new AWS EC2, `edge-installer` / `make aws-up` runs Terraform then the same Ansible path. See [Deployment](deployment.md), [Kubernetes](kubernetes.md), and [Services](services.md).

## Control plane

```text
src/control-plane/app/
├── api/rest/         # health
├── ports/            # MQTTGateway, RateLimiter, connectivity, shell, storage
├── adapters/         # data-plane HTTP, redis/memory, s3/filesystem, ota=none
├── identity/
├── tenancy/
├── devices/
├── audit/
├── mqtt/             # ACL, credentials, ingest, SSE hub
├── core/
└── main.py
```

PostgreSQL is the control-plane database. Vendor systems (MQTT broker, Redis, future OTA) sit behind ports — no generic `DatabaseProvider`.

## Data plane

The **MQTT forwarder** (Go, `src/data-plane/go/cmd/mqtt-forwarder`, Compose service `data-plane`) owns the platform MQTT session. It takes the device topics with an MQTT shared subscription and forwards each payload to `POST {CONTROL_PLANE_URL}/internal/mqtt/ingest`. It acknowledges a message to the broker only once it is done with it: the control plane accepted it, or the forwarder deliberately dropped it (a 4xx, or a 5xx after its retries). Each device's messages stay in order. One forwarder runs per installation; it resumes its broker session after a restart. It also serves the publish/watch API the control plane calls. Contract: [`contracts/mqtt-http.md`](../contracts/mqtt-http.md). Design and settings: [docs/data-plane/mqtt-forwarder.md](data-plane/mqtt-forwarder.md).

### Application data plane (Go)

A second, independent service in [`src/data-plane/go/`](../src/data-plane/go/) serves applications: publish, live subscribe, history and commands over HTTPS and WebSocket, with the [Python SDK](../sdk/python/README.md) on top. It owns the `meteor/v1/...` topics; the MQTT forwarder above keeps the device management topics (`devices/...`). It stores telemetry, events and inference results in ClickHouse and keeps commands in PostgreSQL (its own `dataplane` schema); the control plane database stays PostgreSQL. It pulls a policy snapshot from the control plane and never calls it per message. Overview and design decisions: [docs/data-plane](data-plane/README.md). Contract: [`contracts/data-plane-v1.md`](../contracts/data-plane-v1.md).

The **device event path** (optional, Compose profile `nats`) uses **NATS JetStream** as internal messaging between data-plane services: `device-ingest` subscribes to the device topics (`devices/<id>/metrics|status|events`) with an MQTT shared subscription, binds each message to its device and organization (device directory from the control plane, never the payload) and publishes versioned events (`telemetry.v1.<org>.<device>`, ...); the `rule-processor` and `clickhouse-writer` read them through their own durable consumers. Devices never connect to NATS, and the control plane does not depend on it. Details: [docs/data-plane/jetstream.md](data-plane/jetstream.md).

## Device agent (`meteorcli`)

Source: [`src/device-plane/agent-go/`](../src/device-plane/agent-go/), one static Go binary
(arm64, ARMv6, amd64). It runs as the unprivileged `meteor` user; a socket-activated root helper
does the few privileged operations (systemd units, Docker, Wi-Fi, WireGuard, users, power) from
an allowlist. Local users talk to the agent over `/run/meteorcli/agent.sock`, with a policy per
group (`meteorcli`, `meteorcli-admin`). See [meteorcli internals](meteorcli-go.md).

**Platform adapters** (Raspberry Pi, Jetson, generic Linux) report inventory, metrics and
capabilities with the same field names and action kinds on every board. See
[Device platform](fleet/device-platform.md).

**On a device:** `curl` `install-meteorcli.sh` from the newest GitHub Release. It picks the binary
by `uname -m`, checks `SHA256SUMS`, installs the units, sysusers.d and tmpfiles.d files, and adds
the installing user to `meteorcli-admin`. The agent updates itself from the newest release
(`meteorcli updater`): signed manifest, previous binary kept, automatic rollback when the new
version sends no heartbeat. For first boot from a card's `.meteorenv` and OS images, see
[packaging/firstboot](../src/device-plane/agent-go/packaging/firstboot/README.md) and
[meteorcli](meteorcli.md#first-boot-and-os-images).

**Publish:** automatic. Each merge to `master` that changes the agent runs
[`.github/workflows/agent-release.yml`](../.github/workflows/agent-release.yml): it tags the next
`agent-v<version>` (newest release, patch + 1; [`VERSION`](../src/device-plane/agent-go/VERSION)
is the minimum, bump it for a new minor or major version) and publishes the signed release.

## Provider selection

| Port | Implemented | Reserved (fail fast) |
|------|-------------|----------------------|
| Persistence | PostgreSQL | — |
| `RateLimiter` | `redis`, `memory` | — |
| `MQTTGateway` | Data-plane HTTP → broker | other transports |
| `MqttBroker` | `mosquitto`, `emqx`, `vernemq` | other broker names |
| Telemetry last-value | PostgreSQL columns on `Device` | `timescale`, `clickhouse` |
| `OTAProvider` | `none` | A/B OS updates are the `os_update` artifact kind on the native deploy provider ([OS updates](fleet/os-updates.md)) |
| `DeviceConnectivityProvider` | `wireguard`, `none` | other tunnels later |
| `DeviceShellProvider` | `ssh_gateway`, `echo` (tests), `none` | MQTT PTY later |
| `ObjectStorage` | `s3`, `filesystem` | — |

Broker choice (Mosquitto default, EMQX, VerneMQ), the `MqttBroker` port, and licensing: [MQTT brokers](fleet/mqtt-brokers.md). Full infra inventory: [Licensing](licensing.md).

Artifact binaries live in object storage; PostgreSQL keeps metadata and `storage_key`. See [Artifacts](fleet/artifacts.md).

## Kubernetes

The Helm chart deploys `backend`, `console`, and (with MQTT) `data-plane` and the MQTT broker as separate Deployments. With `dataApi.enabled`, it also deploys the Go application data API (`/v1` on the ingress). API and console scale independently; the data-plane MQTT consumer stays at 1 replica until shared subscriptions exist. See [Kubernetes](kubernetes.md).
