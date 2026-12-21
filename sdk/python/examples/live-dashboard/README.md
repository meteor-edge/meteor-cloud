# Live dashboard inside your app

A container showing how an application built on the SDK can show **its own data** on **its own
page**: live charts and a CSV export. It's built with FastAPI; a Gin service with the Go SDK
follows the same pattern.

![Dashboard](dashboard.png)

How it works:

| Endpoint | SDK call | What it gives the page |
| --- | --- | --- |
| `GET /api/history?field=power&minutes=60` | `telemetry.aggregate(...)` | Averages per bucket, to draw the chart |
| `GET /api/live` (Server-Sent Events) | `telemetry.subscribe(...)` | Every new message, appended to the charts |
| `GET /api/export.csv?minutes=60&fields=power,temperature` | `telemetry.query(...)`, page by page | Raw messages as CSV (numbers only) |
| `GET /api/config` | `telemetry.query(..., limit=1)` | The numeric fields of the latest message |

The MeteorCloud token stays in the service. The browser only talks to the service, so the
service decides who sees what: here one password (`DASHBOARD_PASSWORD`, HTTP Basic auth, any
user name); a real app puts its own login there. All open pages share one live subscription.
A built-in demo publisher (`DEMO_PUBLISH=true`) sends `temperature`, `humidity` and `power`
every 2 s, so the dashboard has data without any other app.

| Variable | Default | Meaning |
| --- | --- | --- |
| `DASHBOARD_PASSWORD` | empty | Password for the page and API (`/healthz` stays open). **Set it before the port is reachable by others**: without it anyone who reaches the port can export the data |
| `DASHBOARD_STREAM` | `demo.metrics` | Stream to chart and export |
| `DEMO_PUBLISH` | `true` | Publish demo readings to that stream. Set `false` to chart another app's data |
| `DEMO_INTERVAL_SECONDS` | `2` | Seconds between demo readings |
| `DEMO_BACKFILL_MINUTES` | `60` | On start, fill an empty stream with this much past demo data, so charts aren't empty |
| `PORT` | `8080` | HTTP port |

Charts show top-level numeric fields named with `A-Z a-z 0-9 _ -`. Exports read at most 7 days
and 200,000 messages (a longer file ends with a line that says it was cut). Use [data exports](../../../../docs/data-plane/exports.md) for more.

## 1. Create the application

Applications are created with the API ([Applications](../../../../docs/data-plane/applications.md)).
The app must be allowed to read and receive the stream it charts, not only publish to it:

```bash
curl -X POST "$API/api/v1/organizations/$ORG/applications" -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"slug": "live-dashboard", "name": "Live dashboard",
       "permissions": {"publish": ["demo.**"], "read": ["demo.**"], "subscribe": ["demo.**"]}}'
```

## 2. Build and push the image (it becomes an artifact)

Build from `sdk/python` so the SDK in this checkout goes into the image. Use the devices' CPU:

```bash
docker buildx build --platform linux/arm64,linux/amd64 \
  -f examples/live-dashboard/Dockerfile \
  -t registry.example.com/acme/live-dashboard:1.0.0 --push sdk/python
```

The push creates a **Docker image** artifact `live-dashboard` version `1.0.0` (**Software →
Artifacts → Docker images**; see [Container registry](../../../../docs/registry.md)).

## 3. Deploy it to a device

**Deploy** the artifact with the settings in [`deploy.json`](deploy.json) as overrides, or
`POST /api/v1/organizations/$ORG/deployments` with that body. `meteorcloud` binds the
container to the application: the agent mounts a device-scoped token and sets
`METEORCLOUD_ENDPOINT` ([Applications deployed to devices](../../../../docs/data-plane/applications.md#applications-deployed-to-devices)).
`secrets` stores `DASHBOARD_PASSWORD` encrypted with the Deploy (console: **Secret environment
values**). Then open
`http://<device>:8080`, or add a public endpoint for port 8080.

## Run it on a laptop

With a credential of the application in `./dashboard.token` (never committed):

```bash
METEORCLOUD_ENDPOINT=http://meteorcloud:8081 docker compose up --build
open http://localhost:8080
```

Or without Docker: `pip install ../.. -r requirements.txt`, then
`METEORCLOUD_ENDPOINT=http://localhost:8081 METEORCLOUD_TOKEN_FILE=./dashboard.token python app.py`.

Tests: `pip install pytest httpx && pytest test_app.py` (a fake client, no MeteorCloud needed).
