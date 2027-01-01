# Agent instructions (MeteorCloud)

These rules apply to **any** coding agent working in this repository (Cursor, Claude Code, Codex, Copilot, Aider, Continue, and others). Humans: see [CONTRIBUTING.md](CONTRIBUTING.md). Architecture: [docs/architecture.md](docs/architecture.md).

## Before you change code

- Read the existing code and contracts first. Do not invent APIs or services.
- Prefer a small, focused diff. Do not rewrite unrelated files.
- Keep the current architecture unless the task explicitly authorizes a change.
- Do not add dependencies, frameworks, services, or abstraction layers without a concrete need.
- Do not split this git repository, re-extract the console, or migrate planes to another language unless asked.

## Third-party licensing (always check)

MeteorCloud is installed for **other companies** (they self-host, or we manage it on their infra). Prefer **permissive** production defaults. Full table: [docs/licensing.md](docs/licensing.md).

When you **add, upgrade, pin, or enable** a third-party image, library, broker, DB, object store, or observability tool:

1. Look up the **license** and version (do not guess).
2. State **Production OK**: `Yes` | `Yes, with limits` | `No (as default)` | `Only with commercial license`.
3. Put a visible **LICENSING RISK** note in your reply (component, license, Production OK, risk, action).
4. If Production OK is not `Yes`, **ask before** making it a default install, public URL, or console product feature.
5. Update [docs/licensing.md](docs/licensing.md) when the inventory changes.

Shortcuts: pin Redis to **7.2**; Mosquitto is the default MQTT broker; EMQX **5.8.6** only unless BSL is reviewed; VerneMQ official image only with its EULA accepted by the operator; no MinIO as commercial production default; Grafana/Loki/Alloy optional localhost ops only.

## Architecture (must follow)

- **Control plane** stays Python (`src/control-plane/`, package `app`).
- **Data plane** and **device plane** may use other languages later. Do not start another migration here. The device agent is Go (`src/device-plane/agent-go/`); the Python agent was removed. The data plane in `src/data-plane/go/` (MQTT forwarder and application data API) is Go.
- Planes must not import one another’s private Python packages. Talk over HTTP, MQTT, and documented contracts ([`contracts/mqtt-http.md`](contracts/mqtt-http.md)).
- PostgreSQL is the control-plane database. Vendor clients stay behind ports/adapters.
- Kubernetes, Terraform, Ansible, and WireGuard belong under `deploy/` / `infrastructure/`, not domain modules.
- VPN is an optional deploy service, not a reason to restructure the repo.
- Console talks only to the control-plane API. Production uses same-origin (`window.location.origin`).
- Device types are catalog rows, not separate codebases.
- The device agent source stays in this repo. Devices install from a GitHub Release (`install-meteorcli.sh`), not by cloning the cloud. A release is the Go `meteorcli`: every merge to `master` that changes the agent is tagged `agent-v<version>` and released by `.github/workflows/agent-release.yml` (patch + 1 by itself; bump `src/device-plane/agent-go/VERSION` only for a new minor or major version); its manifest must be signed with the release key.

## Directory notes

These folders have their own `AGENTS.md`: read it before you work there. `src/control-plane/`, `src/device-plane/agent-go/`, `console/`, `deploy/`.

| Path | Rule |
| --- | --- |
| `console/` | Browser → control-plane HTTP only. Never call the data plane or import device code. |
| `src/control-plane/` | No vendor SDKs in domain services. Data plane is HTTP (`DATA_PLANE_URL`). |
| `src/data-plane/` | MQTT ingest (Go MQTT forwarder, `go/cmd/mqtt-forwarder`) and the Mosquitto image; HTTP to the control plane only. |
| `src/data-plane/go/` | Application data plane (Go): `meteor/v1/...` topics, `/v1` API. Reads control-plane state only through the policy snapshot. Contract: `contracts/data-plane-v1.md`. |
| `sdk/python/` | Public SDK. Talks to the data plane API only; no imports from `src/`. |
| `sdk/go/` | Public Go SDK (own `go.mod`, standard library first). Same rules as `sdk/python/`. |
| `sdk/typescript/` | Public Node.js SDK `@meteorcloud/sdk` (Node 22, no runtime dependencies). Same rules as `sdk/python/`. |
| `sdk/cpp/` | Public C++17 SDK for Linux (CMake; libcurl and nlohmann/json only). Same rules as `sdk/python/`. |
| `sdk/conformance/` | Shared cases every SDK must pass (`make sdk-conformance`). A behaviour change in one SDK gets a case here and a runner change in every SDK. Releases: tag `sdk/<go\|typescript\|cpp>/v<version>` from master, never marked latest ([SDKs](docs/data-plane/sdks.md)). |
| `src/device-plane/agent-go/` | `meteorcli` on the device (Go, the released agent from 0.5.0). Contract: `contracts/device-agent-v1.md`. Standard library first; no imports from `src/data-plane/go/internal`. First-boot and OS image scripts in `packaging/firstboot/`; A/B OS images (Mender default, Kairos optional) in `packaging/os-image/` and `scripts/os-image/` ([OS updates](docs/fleet/os-updates.md)). See `docs/meteorcli.md` and `docs/meteorcli-go.md`. |
| `src/device-plane/bridge/` | `meteor-bridge` (Go), the MeteorHub app that reads the device's local broker and sends `meteor.thing/v1` messages to the data API over HTTPS. Never connects to NATS or the cloud broker. Profiles are golden-file tested (`testdata/`). Standard library first; imports nothing from other planes. |
| `src/device-plane/hub-images/` | Our builds of upstream images for MeteorHub apps (upstream unmodified, only pinned additions). The catalog itself is `src/control-plane/app/hub/catalog/` ([README](src/control-plane/app/hub/catalog/README.md)). |
| `src/device-plane/gateway/` | Host process: poll `/internal/connectivity/*`, `wg set`. HTTP only. |
| `deploy/` | Images, Compose, Ansible, Helm, env. Not business logic. |

## Quality

- Never commit secrets, credentials, private keys, tokens, or real env files that contain them.
- Preserve existing HTTP/MQTT compatibility unless a breaking change is explicitly requested.
- Add or update tests for behavior changes.
- When install, config, contracts, CLI, or operator workflows change, update the matching page under `docs/` ([docs/README.md](docs/README.md)) in the same change. Keep it short and actionable. Edit an existing page rather than adding one. Leave refactors and internal renames out of docs.
- Run the relevant tests (`make test`, or `make backend-test` / `data-api-test` / `sdk-test` / `sdk-go-test` / `sdk-ts-test` / `sdk-cpp-test` / `sdk-conformance` / `agent-test` / `agent-contract-test` / `console-test` / `make check-plane-imports`). Report exactly what ran and what did not.
- Do not claim tests, deploys, or installs succeeded unless they actually ran and passed.

## Keeping these instructions useful

Every line here is read at the start of every agent session, so keep it short and true.

- When an agent repeats a mistake or a lesson is learned the hard way, record it in the narrowest place that fits:
  - a rule for the whole repo goes in this file
  - a rule for one folder goes in that folder's `AGENTS.md`
  - a procedure of several steps goes in a skill under `.claude/skills/`
  - a fact a test, linter or CI check could enforce goes there instead of in prose
- Never put personal or lab details in the repo: IPs, accounts, DNS zone IDs, passwords.
- Link to `docs/` instead of copying it. Delete rules that no longer hold.

## Cursor Cloud

Cloud Agent machines already have Python 3.13 (`python` on `PATH`, venv at `/opt/meteorcloud-venv`), Node 22, and Docker (`fuse-overlayfs`). Boot starts the laptop Compose stack (`make dev`) and runs `make seed`.

| Surface | URL |
| --- | --- |
| Console | http://localhost:5173 |
| Control plane | http://localhost:8000 |
| Data plane | http://localhost:8081/health |

Open the console at `localhost`, not `127.0.0.1` (API CORS allows the former). Seed login: `owner@example.com` / `dev-password-123`. `make test` needs the published Postgres on `localhost:5432`.

## Further reading

- [CONTRIBUTING.md](CONTRIBUTING.md)
- [docs/architecture.md](docs/architecture.md)
- [docs/development.md](docs/development.md)
- Cursor-only extras (ignore if you are not Cursor): `.cursor/rules/` (includes `third-party-licensing.mdc`)
