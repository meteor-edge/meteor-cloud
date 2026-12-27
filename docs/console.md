# Operator console

The console is the operator UI in this repository (`console/`). The browser talks **only** to the control-plane API (`VITE_API_BASE_URL`). **Documentation** (sidebar, header, footer) opens the console's own `/docs` page: this `docs/` folder, starting at [README](README.md), with a page list, working links between pages (links to files outside `docs/` open on GitHub) and search. Set `VITE_DOCS_BASE_URL` to link another docs site instead.

## Local development

```bash
make install-console
make dev-console    # http://localhost:5173
```

Full stack (API + console + optional MQTT): `make dev`. See [Getting started](getting-started.md) and [Development](development.md).

## Production image

```bash
# docs=docs: the docs/ folder the /docs page is built from
docker build --build-context docs=docs \
  --build-arg VITE_API_BASE_URL=https://api.example.com \
  -t ghcr.io/meteor-edge/meteorcloud-console:0.1.0 console
```

Compose and Helm deploy the console next to the control plane. Point `VITE_API_BASE_URL` at the public API origin operators will use.

### Security headers

The console's nginx (`console/nginx.conf`) sends a Content-Security-Policy (scripts only from
the console's own origin; styles also inline and from Google Fonts), `X-Frame-Options: DENY`,
`X-Content-Type-Options: nosniff`, `Referrer-Policy: same-origin`, a restrictive
`Permissions-Policy`, and HSTS (browsers ignore it over plain HTTP). The API adds
`nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer` and
`Content-Security-Policy: default-src 'none'` to its own responses (not to `/docs` and `/redoc`).
If you add a third-party script or font to the console, extend the CSP in `nginx.conf`.

## Fleet UI

- **Public app addresses** — on a device's page, under its public URLs; a deployed app's address also appears as a link in the device's software list once it is ready. The address is a name plus the device's public ID (`shop-k7m2x.<domain>`): the name starts as the app's name and you can change it. Checked for availability as you type. Create from a device page or optionally when deploying to a single device. See [Endpoints](fleet/endpoints.md).
- **Monitoring → Dashboards** — the metrics you choose from devices and apps on one page, shared with the organization. The device and time range are in the address, so a link opens the same view. See [Dashboards](dashboards.md).
- **Device → Data** — the numbers that apps on the device publish to their own streams with the SDK. One list of all metrics, grouped by app and sorted by name, each with its newest value and when it came in; the search finds a metric in any app. Click a metric for its chart (same ranges as device telemetry, `application.read`). Needs the data API with ClickHouse. *Create alert* under the chart opens the rule editor for that metric; *Add to dashboard* puts it on a [dashboard](dashboards.md), and *Create dashboard from this device* builds one from everything it reports. *Download CSV* on an app saves the raw values of the chosen metrics between two dates, up to 16 metrics and 31 days (one row per message, at most 1,000,000). See [Device telemetry](data-plane/device-telemetry.md#app-data).
- **Device → Terminal** — browser SSH over WireGuard (`device.shell`). See [Connectivity](fleet/connectivity.md).
- **Device → Software → a workload** — what runs, health history, its logs, and restart, stop and start (`software.manage`). See [Software on a device](fleet/software.md).
- **Device → Logs** — follow and search systemd, Docker, nginx and journal logs over WireGuard (`device.logs`). See [Device logs](fleet/logs.md).

**System health** (left menu, and a summary on the organization's Overview) lists the services of this
installation in plain words: what each is for, whether it works, and what stops working without it.
*Has a problem* means it answers but reports it is not ready; the reason is in the API's log.
*Switched off* means its Compose profile or setting is not on. The page works while the database is
down. Only platform admins (`is_superuser`; the first administrator is one) see the page, its link and
the summary. `GET /api/v1/system/services` returns the same list to them. After someone becomes a
platform admin, they have to sign in again.

The control plane checks every service each minute (`SERVICE_MONITOR_INTERVAL_SECONDS`, `0` turns it
off) and keeps the uptime per day and past problems for 90 days. Under **Alerts** on the same page,
add an email address, Telegram chat, Slack webhook or `https` webhook on a public address. It gets a
message when a service failed 3 checks in a row and when it works again. These alerts do not go
through the rule processor and still arrive while the database is down. Email uses the mail server of
[rule alarms](rules.md) (`RULES_SMTP_*`). If the main server itself stops, the message comes after it
is back; use an outside uptime check on `/api/v1/health` to know at once.

**Images** lists the organization's container images ([registry](registry.md)); **Deploy** on a tag opens
the Deploy of that image. **Device → Installed → Deploy app** deploys any app to that device
([Apps on a device](fleet/software.md#apps-on-a-device)).

An app's page under **Software → Artifacts** has a **Connection to MeteorCloud** switch once the app was deployed. **Turn off** stops it sending data and receiving commands on every device, and blocks new Deploys of it until you turn it on again. The identity behind it is created by the Deploy; everything else about it is in the API. See [Applications and credentials](data-plane/applications.md).

**Settings → Data export** — owners and admins add an S3 bucket; MeteorCloud then writes hourly
Parquet files of application data. See [Data exports](data-plane/exports.md).
