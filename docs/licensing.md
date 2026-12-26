# Third-party component licensing

Guidance for images and tools MeteorCloud can start. **Not legal advice.**

**Product model:** customers **self-host** MeteorCloud, or MeteorEdge **manages it on their infrastructure**. Prefer **permissive** licenses (Apache 2.0, MIT, BSD, PostgreSQL) for anything that is a **production default**. Application code (control plane, data plane, console, `meteorcli`) is separate from these vendor processes.

## Production OK (read this first)

| Component | Role | License | Production OK? | Meaning |
| --- | --- | --- | --- | --- |
| PostgreSQL | Database | [PostgreSQL](https://www.postgresql.org/about/licence/) | **Yes** | Fine to ship as default |
| Traefik (open-source Proxy) | HTTPS proxy | [MIT](https://github.com/traefik/traefik/blob/master/LICENSE.md) | **Yes** | Fine to ship as default |
| Redis **7.2** (pinned) | Optional cache / rate limits | [BSD-3-Clause](https://redis.io/legal/licenses/) (≤7.2) | **Yes** | OK when enabled. Pin `redis:7.2-alpine`. Do **not** use floating `redis:7` / `7-alpine` (tracks 7.4+ RSALv2/SSPLv1) |
| Eclipse Mosquitto **2.x** (Debian package, in `meteorcloud/mosquitto`) | MQTT broker (**default**) | [EPL-2.0 OR EDL-1.0 (BSD-3-Clause)](https://github.com/eclipse-mosquitto/mosquitto/blob/master/LICENSE.txt) | **Yes** | Fine to ship as default. Unmodified; our auth plugin is separate MeteorCloud code. Single node only |
| EMQX **5.8.6** (single node) | Optional MQTT broker (`MQTT_PROVIDER=emqx`) | Apache 2.0 | **Yes** | OK as shipped, but **no upstream security fixes since 2026-02-28**. Details: [MQTT brokers](fleet/mqtt-brokers.md#emqx) |
| VerneMQ (official `vernemq/vernemq` image) | Optional MQTT broker (`MQTT_PROVIDER=vernemq`) | Source: Apache 2.0. Official builds: [VerneMQ EULA](https://vernemq.com/vernemq-licenses.html) | **Only with commercial license** | Off by default; starts only with `VERNEMQ_ACCEPT_EULA=yes`. Commercial use of the official image needs a VerneMQ subscription, or build your own image from source. [MQTT brokers](fleet/mqtt-brokers.md#vernemq) |
| ClickHouse **25.8** (`clickhouse/clickhouse-server:25.8-alpine`) | Optional store for application data (profile `clickhouse`) | [Apache 2.0](https://github.com/ClickHouse/ClickHouse/blob/master/LICENSE) | **Yes** | Unmodified image, reached over its HTTP interface; no ClickHouse library is linked into MeteorCloud. ClickHouse Cloud and its enterprise features are separate products and are not used |
| NATS Server **2.15.3** (`nats:2.15.3-alpine`) | Optional internal messaging for the device event path (profile `nats`) | [Apache 2.0](https://github.com/nats-io/nats-server/blob/main/LICENSE) | **Yes** | Unmodified image, internal only (devices never connect). Synadia's commercial add-ons are separate products and are not used. Re-check the license on every upgrade |
| CNCF Distribution **3.1.2** (`registry:3.1.2`) | Optional container registry (profile `registry`) | [Apache 2.0](https://github.com/distribution/distribution/blob/main/LICENSE) | **Yes** | Unmodified image, off by default. No Distribution code is linked into MeteorCloud. Stores images on the artifact storage choice (not MinIO in production) |
| Filesystem or customer S3 / R2 / GCS | Artifacts | N/A / cloud contract | **Yes** | **Preferred** production storage |
| WireGuard / Docker | VPN / runtime | GPL family / Apache 2.0 | **Yes** | Normal host infra |
| Prometheus / Alertmanager / node_exporter | Metrics / alerts | Apache 2.0 | **Yes** | Default ops stack on `make up` / installer; fine |
| kube-prometheus-stack **93.1.1** (Prometheus Operator, kube-state-metrics) | Local k3d monitoring (`make k8s-deploy`, opt out with `OBS=0`) | [Apache 2.0](https://github.com/prometheus-community/helm-charts) | **Yes** | Local k3d only (default on for that path). Its bundled Grafana follows the Grafana row. Production clusters bring their own Prometheus |
| Grafana / Loki / Alloy | Ops dashboards / logs | AGPLv3 | **Yes, with limits** | Default **operator** tools on **localhost / SSH** only (`make up`, installer, local k3d). Opt out with `OBS=0` / `observability.enabled: false`. **Not** a customer-facing MeteorCloud UI feature. See [below](#grafana--loki--alloy-yes-with-limits) |
| Data API Go modules: `pgx` (MIT), `prometheus/client_golang` (Apache 2.0), `google/uuid`, `golang.org/x/time` and `golang.org/x/net` (`dns/dnsmessage` in `lan-dns`) (BSD-3-Clause), `coder/websocket` (ISC), `eclipse/paho.golang` (EPL-2.0 **or** EDL-1.0, BSD-3-Clause style), `nats-io/nats.go`, `nkeys`, `nuid` (Apache 2.0), `klauspost/compress` (BSD-3-Clause / Apache 2.0 / MIT) | Application data plane and device event services (`src/data-plane/go`) | Permissive | **Yes** | Linked into the `data-api` image binaries. `nats-io/nats-server/v2` (Apache 2.0) and its dependencies (`nats-io/jwt`, `minio/highwayhash`, `google/go-tpm`: Apache 2.0; `antithesis-sdk-go`: MIT) are only linked into tests (embedded JetStream server), never shipped. `paho.golang` is used unmodified under its EDL-1.0 option, like the Python `paho-mqtt` the platform already uses |
| Go device agent module: `eclipse/paho.golang` v0.22.0 (EPL-2.0 **or** EDL-1.0, BSD-3-Clause style); only its `paho` and `packets` packages | MQTT session of the Go `meteorcli` (`src/device-plane/agent-go/internal/bus`) | Permissive | **Yes** | Linked into the `meteorcli` binary shipped to devices; used unmodified under the EDL-1.0 option (the data plane uses v0.24.0). `autopaho` is not used, so `gorilla/websocket` is not linked |
| Go device agent modules: `golang.org/x/net` v0.50.0 (only `dns/dnsmessage` and `ipv4`) and `golang.org/x/sys` (BSD-3-Clause, the Go project) | mDNS answers for `meteor-<public id>.local` (`src/device-plane/agent-go/internal/localname`) | Permissive | **Yes** | Linked into `meteorcli`. `dnsmessage` is the same code the Go standard library vendors for its resolver. v0.50.0 is the newest release that still builds with the agent's Go 1.24. No other third-party Go modules in the agent |
| MeteorHub Bridge Go module: `eclipse/paho.golang` v0.22.0 (EPL-2.0 **or** EDL-1.0, BSD-3-Clause style); only its `paho` and `packets` packages | `meteor-bridge` image, the MeteorHub app that forwards a device's local broker to the data API (`src/device-plane/bridge`) | Permissive | **Yes** | Linked into the `meteor-bridge` binary shipped to devices, unmodified under the EDL-1.0 option. Image base `alpine` (MIT and others, like the other images). No other third-party Go modules |
| MeteorHub app **Mosquitto (local broker)**: official `eclipse-mosquitto:2.1.4-alpine`, pinned by digest | Device-local broker that MeteorHub apps share (`app/hub/catalog/mosquitto`), and the open MQTT ports of the Zigbee2MQTT app | [EPL-2.0 OR EDL-1.0](https://github.com/eclipse-mosquitto/mosquitto/blob/master/LICENSE.txt) | **Yes** | Unmodified, runs on the device only. The shared one is on the device's loopback; Zigbee2MQTT's opens 1883 and 9001 on its network |
| MeteorHub app **ThingsBoard IoT Gateway** 3.8.6: our image `hub-tb-gateway` = official `thingsboard/tb-gateway` (pinned) + `pymodbus` 3.9.2 (BSD-3-Clause), `pyserial` 3.5 and `pyserial-asyncio` 0.6 (BSD) | Modbus TCP gateway on the device (`app/hub/catalog/thingsboard-gateway`, `src/device-plane/hub-images/tb-gateway`) | [Apache-2.0](https://github.com/thingsboard/thingsboard-gateway/blob/master/LICENSE) | **Yes** | Upstream unmodified; the libraries it would pip install at start are added at build time with hashes. The image also contains LGPL-3.0 Python libraries (`asyncua`, `python-can`) for connectors this app does not enable; unmodified, so LGPL obligations are met by shipping them as is |
| MeteorHub app **Zigbee2MQTT** 2.14.4: official `koenkk/zigbee2mqtt`, pinned by digest (its Zigbee libraries `zigbee-herdsman` and `zigbee-herdsman-converters` are MIT) | Optional Zigbee gateway on the device, only when a user installs it (`app/hub/catalog/zigbee2mqtt`) | [GPL-3.0](https://github.com/Koenkk/zigbee2mqtt/blob/master/LICENSE) | **Yes, with limits** | Approved by the owner as an optional app: official image unmodified, in its own container, configured by environment and talking to MeteorCloud only over MQTT, so no MeteorCloud code is combined with it. Distributing the image to devices: point to the upstream source of the same tag (the app's `LICENSE.md` does). Never modify or rebuild it, never make it a default install |
| MeteorHub app **Z-Wave JS UI** 11.28.1: official `zwavejs/zwave-js-ui`, pinned by digest (driver `zwave-js`, MIT) | Optional Z-Wave gateway on the device (`app/hub/catalog/zwave-js-ui`) | [MIT](https://github.com/zwave-js/zwave-js-ui/blob/master/LICENSE) | **Yes** | Upstream unmodified; our start script (`files/meteor-settings.mjs`, ours) writes its broker, topic and login settings |
| MeteorHub app **ChirpStack** 4.20.2 with **ChirpStack Gateway Bridge** 4.1.2, `postgres:17.12-alpine` and `valkey/valkey:9.2.2-alpine`, all official images pinned by digest; region files from chirpstack-docker (MIT) | Optional LoRaWAN network server on the device (`app/hub/catalog/chirpstack`) | [MIT](https://github.com/chirpstack/chirpstack/blob/master/LICENSE) (ChirpStack, Gateway Bridge, chirpstack-docker), [PostgreSQL](https://www.postgresql.org/about/licence/), [BSD-3-Clause](https://github.com/valkey-io/valkey/blob/unstable/COPYING) (Valkey) | **Yes** | Upstream unmodified. Valkey instead of Redis, per the Redis rule above; our start script (`files/start.sh`) only sets the admin password before the API opens |
| MeteorHub app **Node-RED** 5.0.12: official `nodered/node-red`, pinned by digest | Optional flow editor on the device (`app/hub/catalog/node-red`) | [Apache-2.0](https://github.com/node-red/node-red/blob/master/LICENSE) | **Yes** | Upstream unmodified; our settings file sets the editor login. Palette nodes a user installs carry their own licenses (the user's choice, not shipped by us) |
| MeteorHub app **Home Assistant** 2026.12.3: official `homeassistant/home-assistant` (Docker Hub copy of the GHCR image, same digest), pinned | Optional home and building automation on the device (`app/hub/catalog/home-assistant`) | [Apache-2.0](https://github.com/home-assistant/core/blob/dev/LICENSE.md) | **Yes** | Upstream unmodified; our start script creates the owner account. Integrations install their own Python packages at runtime, each with its own license (the user's choice, not shipped by us) |
| MeteorHub app **Uptime Kuma** 2.5.13: official `louislam/uptime-kuma`, pinned | Optional uptime monitoring on the device (`app/hub/catalog/uptime-kuma`) | [MIT](https://github.com/louislam/uptime-kuma/blob/master/LICENSE) | **Yes** | Upstream unmodified; our start script sets the admin login |
| MeteorHub app **Telegraf** 1.41.0: official `telegraf`, pinned | Optional OPC UA and system metrics collector on the device (`app/hub/catalog/telegraf`) | [MIT](https://github.com/influxdata/telegraf/blob/master/LICENSE) | **Yes** | Upstream unmodified; plugins are built in (OPC UA via gopcua, MIT) |
| MeteorHub app **InfluxDB 3 Core** 3.12.4: official `influxdb:3.12.4-core`, pinned | Optional time series history on the device (`app/hub/catalog/influxdb`) | [MIT](https://github.com/influxdata/influxdb/blob/main/LICENSE-MIT) or [Apache-2.0](https://github.com/influxdata/influxdb/blob/main/LICENSE-APACHE) | **Yes** | Upstream unmodified, usage report off. InfluxDB 3 Enterprise (commercial) is not used |
| MeteorHub app **Frigate** 0.18.4: official `ghcr.io/blakeblackshear/frigate`, pinned | Optional camera recorder with object detection on the device (`app/hub/catalog/frigate`) | [MIT](https://github.com/blakeblackshear/frigate/blob/dev/LICENSE) | **Yes** | Upstream unmodified; "Frigate" is a trademark of Frigate, Inc., named only to say what is installed. The image bundles ffmpeg and detection models under their own licenses (not modified or redistributed by us) |
| `jsonschema` 4.x (with `referencing`, `rpds-py`, `attrs`, `jsonschema-specifications`) and `rfc3339-validator` | Test only: checks `/api/v1/agent/*` answers and agent messages against `contracts/schemas/agent` (control-plane dev extra, `tests/agent-contract`) | [MIT](https://github.com/python-jsonschema/jsonschema/blob/main/COPYING) (all six MIT) | **Yes** | Never shipped in an image or on a device. `tests/agent-contract` also starts the unmodified `eclipse-mosquitto:2` image (Mosquitto row) |
| `debian:12.8-slim` image with Debian `systemd` | Test only: `src/device-plane/agent-go/test/systemd` boots systemd in a container to check the meteorcli units, sockets and permissions | Mixed (systemd LGPL-2.1+, Debian userland GPL family) | **Yes** | Built and run in CI and by developers only; never shipped or pushed. Unmodified Debian packages |
| `pymodbus` 3.16.3 and the `python:3.13-alpine` image | Test only: the simulated Modbus device and the stand-in data API of the MeteorHub end-to-end test (`tests/hub-e2e`, `make hub-e2e`) | [BSD-3-Clause](https://github.com/pymodbus-dev/pymodbus/blob/dev/LICENSE) (pymodbus), [PSF-2.0](https://docs.python.org/3/license.html) (Python) | **Yes** | Run in CI and by developers only, never shipped. pymodbus is pinned by hash and installed offline in the container |
| `chirpstack-api` 4.8.0 (MIT), `protobuf` 6.33.5 (BSD-3-Clause), `googleapis-common-protos` 1.76.0 (Apache-2.0) | Test only: the simulated LoRaWAN gateway and sensor of the MeteorHub end-to-end test (`tests/hub-e2e/lorawan_sim.py`), pure Python wheels pinned by hash | MIT / BSD-3-Clause / Apache-2.0 | **Yes** | Never shipped |
| OPC PLC `mcr.microsoft.com/iotedge/opc-plc` (pinned by digest) | Test only: the simulated OPC UA PLC of the MeteorHub end-to-end test | [MIT](https://github.com/Azure-Samples/iot-edge-opc-plc/blob/main/LICENSE) | **Yes** (not shipped) | None |
| Python SDK dependencies: `httpx`, `websockets` | `sdk/python` | BSD-3-Clause | **Yes** | Installed by application developers alongside the SDK |
| Go SDK dependency: `github.com/coder/websocket` v1.8.15 | `sdk/go` | ISC | **Yes** | Pulled by `go get` into application builds |
| TypeScript SDK dev tooling: `typescript` 5.9 (Apache 2.0), `vitest` 5 (MIT), `@types/node` 22 (MIT) | `sdk/typescript` build and tests | Permissive | **Yes** | Dev only. The published package `@meteorcloud/sdk` has no runtime dependencies (Node 22 standard library only) |
| C++ SDK dependencies: `libcurl` (curl license, MIT style), `nlohmann/json` 3.9+ (MIT); tests: GoogleTest (BSD-3-Clause) | `sdk/cpp` | Permissive | **Yes** | Linked into application builds from the system packages (`libcurl4-openssl-dev`, `nlohmann-json3-dev`); the SDK vendors no source. libcurl's TLS backend comes from the system (OpenSSL 3, Apache 2.0, on Debian and Ubuntu). GoogleTest is test only, never shipped |
| `pg8000` 1.31 (with `scramp`, `python-dateutil`) | SDK example `sdk/python/examples/stream-to-database` | [BSD-3-Clause](https://github.com/tlocke/pg8000/blob/main/LICENSE) (scramp MIT-0, python-dateutil Apache 2.0 / BSD-3-Clause) | **Yes** | Example only, run by the customer against their own database. Chosen over `psycopg` (LGPL-3.0) to keep the example permissive |
| `golang:1.27-alpine` (build) / `alpine:3.24` (runtime) images | Data API image | BSD-3-Clause (Go) / MIT and GPL-2.0 userland (Alpine, BusyBox) | **Yes** | Unmodified base image; only the static Go binary is added. Same position as the other Alpine-based images |
| `psycopg` 3 (`psycopg[binary]`, control plane) | PostgreSQL driver | [LGPL-3.0](https://github.com/psycopg/psycopg/blob/master/LICENSE.txt) (wheel bundles libpq: PostgreSQL licence) | **Yes** | Used unmodified as a library, installed from PyPI into the image. LGPL lets us ship it in a commercial product as long as it is not modified and can be replaced |
| Terraform **>= 1.6** | Installer provisioning (`make aws-up`, `edge-installer`) | [BSL 1.1](https://github.com/hashicorp/terraform/blob/main/LICENSE) | **Yes, with limits** | A tool the operator installs and runs; MeteorCloud does not ship it. Allowed for provisioning; do not bundle Terraform in a product offered as a competing service. **OpenTofu** (MPL-2.0) works too: the installer uses `tofu` when `terraform` is not installed, or set `EDGE_INSTALLER_TERRAFORM` / `make TERRAFORM=tofu` |
| Ansible | Installer (`make up`) | [GPL-3.0](https://github.com/ansible/ansible/blob/devel/COPYING) | **Yes** | A tool run on the host, not linked into or shipped inside MeteorCloud images |
| Device OS images (Raspberry Pi OS / Debian + Docker + `meteorcli`) | Golden images made with Meteor Imager | Mixed (GPL kernel and userland, Apache 2.0 Docker, Apache 2.0 agent) | **Yes, with obligations** | Handing an image to a customer is redistribution of GPL software: offer the corresponding source (Debian / Raspberry Pi OS source archives) and include [NOTICE](../NOTICE.md) |
| Mender client 5.x (`mender-update`, `mender-auth`; C++, standalone mode, daemons masked) | On-device OS engine of A/B images (default engine, [OS updates](fleet/os-updates.md)) | [Apache 2.0](https://github.com/mendersoftware/mender/blob/master/LICENSE) (bundled `nlohmann/json`, `yaml-cpp`, `tiny-process-library`: MIT; `optional-lite`: BSL-1.0; `expected`: CC0-1.0; `lmdbxx`: Unlicense) | **Yes, with obligations** | Installed by `mender-convert` into A/B images only, unmodified. Keep its licence and NOTICE in the image. **No Mender server** (open source server AGPL-3.0, enterprise commercial) and no commercial client add-ons are used. Its Debian runtime libraries (libarchive, LMDB, OpenSSL, Boost, GLib…) follow the device image row |
| U-Boot (installed by `mender-convert` on Raspberry Pi) | Bootloader of Mender A/B images: switches and falls back between slots | [GPL-2.0](https://github.com/u-boot/u-boot/blob/master/Licenses/README) | **Yes, with obligations** | Redistributed in every A/B image: offer the **exact** corresponding source (the U-Boot tag and Mender patches of the `mender-convert` release used) next to each `.img` |
| `mender-convert` **5.3.x**, `mender-artifact` | Build tools that turn a golden image into an A/B image and `.mender` files (`scripts/os-image/build-mender-ab.sh`) | [Apache 2.0](https://github.com/mendersoftware/mender-convert/blob/master/LICENSE) | **Yes** | Run by the image builder, not shipped (only their output is) |
| Kairos (`kairos-agent`, Kairos base images) | Optional on-device OS engine (`engine: kairos`) | [Apache 2.0](https://github.com/kairos-io/kairos/blob/master/LICENSE) ([kairos-agent](https://github.com/kairos-io/kairos-agent/blob/main/LICENSE)) | **Yes, with obligations** | Only in images the customer builds `FROM` a Kairos base; the base's distribution packages carry their own licences (GPL family), same obligations as the device image row |
| MinIO | S3-compatible artifacts | [AGPLv3](https://github.com/minio/minio) | **No (as default)** | Dev/lab only. The dev image is `bitnamilegacy/minio` (frozen by Bitnami, no updates) and MinIO no longer publishes free images: keep it for local tests only. Production Ansible/Helm default to **filesystem** or real S3. Do not make MinIO the commercial default |
| `cryptography` (Python, control plane) | Encrypts a Wi-Fi password while it waits for its device (AES-GCM) | [Apache-2.0 OR BSD-3-Clause](https://github.com/pyca/cryptography/blob/main/LICENSE) | **Yes** | Permissive. Direct dependency |
| `PyJWT` (Python, control plane) | Signs console access tokens and artifact download tickets (HS256) | [MIT](https://github.com/jpadilla/pyjwt/blob/master/LICENSE) | **Yes** | Replaced `python-jose` (MIT, slow to fix CVEs) |
| `marked` 18.4 (npm, console) | Renders the docs pages (`/docs`) from the repository's Markdown | [MIT](https://github.com/markedjs/marked/blob/master/LICENSE.md) | **Yes** | Permissive, no dependencies |
| Board maker logos: Raspberry Pi, NVIDIA (artwork from Simple Icons 16.41.0, CC0-1.0) and BeagleBoard.org (its own logo download) | Device type icons in the console (`console/src/components/fleet/BrandIcons.tsx`) | Trademarks; the artwork licence gives no trademark rights | **No (as default)** without permission | In use by explicit decision (2026-12-17). See [below](#board-maker-logos) |
| EMQX **5.9+** cluster | MQTT HA | BSL 1.1 | **Only with commercial license** | Multi-node / some commercial cases need an [EMQ deal](https://www.emqx.com/en/contact). Do not bump casually |

**One-line policy**

> Production defaults = **Yes**, plus **Yes, with limits** only when the limit is met (ops on localhost / SSH, not product UI).  
> **Yes, with limits** = customer’s (or our) ops team on that install, not end-user product UI. Grafana/Loki/Alloy may be **on by default** under that limit; operators opt out with `OBS=0` / `observability.enabled: false`.  
> **No (as default)** / **Only with commercial license** = do not enable without an explicit decision.

## Grafana / Loki / Alloy (“Yes, with limits”)

| OK | Not OK (without counsel / Grafana commercial terms) |
| --- | --- |
| Default ops stack on localhost / SSH; clear opt-out (`OBS=0`) | Marketing “Observability included” that is really public Grafana |
| Grafana on `127.0.0.1`, access via SSH tunnel (or k3d port-forward) | Grafana on the public Traefik hostname for all users |
| Customer SRE or MeteorEdge ops debugging **that** deployment | Multi-tenant SaaS where every customer opens Grafana in the browser as a MeteorCloud feature |
| Unmodified images as sidecars next to the app | Shipping modified Grafana/Loki without AGPL compliance |

AGPL does **not** by itself force MeteorCloud’s Python/React code to become AGPL when these run as separate containers. Risk rises when you **offer Grafana/Loki as a network service to customers**.

## Board maker logos

The console shows these logos only to identify the hardware, with a trademark notice on the Device
Types page. No permission has been obtained yet. Ask each owner before a commercial release:

- [Raspberry Pi](https://www.raspberrypi.com/trademark-rules/): logo use is tied to genuine Raspberry Pi products, with attribution; ours is pink with slightly thicker lines
- [NVIDIA](https://www.nvidia.com/en-us/about-nvidia/legal-info/logo-brand-usage/): needs written authorization
- [BeagleBoard.org](https://www.beagleboard.org/brand-use): the dog should appear with the "BeagleBoard.org" text and at least 45 px high; our small icon does neither

To go back to neutral icons, change `icon` in `console/src/lib/deviceFamilies.ts`.

## Pins and where they live

| Component | Compose | Helm |
| --- | --- | --- |
| PostgreSQL | `deploy/compose/control-plane.yml` → `postgres:16-alpine` | `values.yaml` → `postgres.bundled.image` |
| Redis | `deploy/compose/control-plane.yml` → `redis:7.2-alpine` | `values.yaml` → `cache.redis.bundled.image` |
| Traefik | `deploy/compose/docker-compose.prod.yml` → `traefik:v3.3` | `values.yaml` → `ingress.traefik.image` |
| Mosquitto | `src/data-plane/broker/mosquitto/Dockerfile` (`debian:trixie-slim` + `mosquitto`) | `values.yaml` → `mqtt.mosquitto.image` |
| EMQX | `deploy/compose/data-plane.yml` → `emqx/emqx:5.8.6` | `values.yaml` → `mqtt.emqx.image` |
| VerneMQ | `deploy/compose/data-plane.yml` → `vernemq/vernemq:2.2.1` (`VERNEMQ_IMAGE`) | not in the chart (external only) |
| ClickHouse | `deploy/compose/data-plane.yml` → `clickhouse/clickhouse-server:25.8-alpine` | `clickhouse.enabled` |
| NATS Server | `deploy/compose/data-plane.yml` → `nats:2.15.3-alpine` | `nats.enabled` (image `nats:2.15.3-alpine`) |
| Data API base images | `src/data-plane/go/Dockerfile` → `golang:1.27-alpine`, `alpine:3.24` | not in the chart |
| Data API Go modules | `src/data-plane/go/go.mod` | same |
| SDK conformance harness (test only, `coder/websocket` ISC) | `sdk/conformance/go.mod` | not shipped |
| Go meteorcli systemd test (test only) | `src/device-plane/agent-go/test/systemd/Dockerfile` → `debian:12.8-slim` | not in the chart |
| CNCF Distribution | `deploy/compose/control-plane.yml` → `registry:3.1.2` (`REGISTRY_IMAGE`) | `registry.image` |
| MinIO (dev) | `deploy/compose/control-plane.yml` (`MINIO_IMAGE`) | not in the chart |
| Observability | `deploy/compose/docker-compose.observability.yml` | not in the chart |

## Automated check

CI job **Supply chain → Licences of shipped dependencies** (`.github/workflows/supply-chain.yml`) runs
`scripts/check_licenses.py` on the console's production npm packages, the Python services
and SDK (with all their dependencies), and the Go binaries (`go-licenses`). GPL, AGPL, LGPL, SSPL,
BSL/BUSL, Commons Clause, Elastic and unknown licences fail the job unless the package is listed in
`ALLOWED` in that script with a reason (today: `psycopg`, LGPL-3.0, used unmodified). Dev tooling
and container images are not covered; images stay in the table above.

## For coding agents

When adding or upgrading a third-party dependency or image, check this page, state **Production OK**, and surface a **LICENSING RISK** note to the human. Rules: [AGENTS.md](../AGENTS.md), Cursor `.cursor/rules/third-party-licensing.mdc`.

## Upstream references

- [Mosquitto licence](https://github.com/eclipse-mosquitto/mosquitto/blob/master/LICENSE.txt)
- [EMQX Licensing FAQ](https://www.emqx.com/en/content/license-faq), [EMQX 5.8 end-of-life notice](https://www.emqx.com/en/news/a-notice-on-the-emqx-5-8-open-source-version)
- [VerneMQ licences](https://vernemq.com/vernemq-licenses.html)
- [Redis licenses](https://redis.io/legal/licenses/)
- [MinIO / AGPL](https://github.com/minio/minio)
- [Traefik LICENSE (MIT)](https://github.com/traefik/traefik/blob/master/LICENSE.md)
- [PostgreSQL licence](https://www.postgresql.org/about/licence/)
