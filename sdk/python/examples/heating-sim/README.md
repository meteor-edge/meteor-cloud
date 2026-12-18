# Heating simulator

Simulates the heat pumps of five houses and publishes their data with the Python SDK, one
device-scoped credential per device, so each device's page shows its own heating charts. Use it to
try app charts, alert rules and the SDK without hardware.

| File | What it does |
| --- | --- |
| `setup.sh` | Creates the `heating-sim` application and one credential per device; writes `tokens/<device_id>.token` |
| `sim.py` | One thread and one `MeteorClient` per token file; publishes `heating.metrics` and `heating.events` |
| `Dockerfile`, `compose.yaml` | The same simulator in a container on the local stack's network |

## Run

You need a MeteorCloud stack with the ClickHouse event store, which is the Compose default
(`make dev`, then `make seed`), plus `curl`, `jq` and Python 3.10 or newer.

```bash
cd sdk/python/examples/heating-sim
./setup.sh                          # application + 5 credentials, tokens in ./tokens (mode 600)
pip install ../..                   # the SDK (sdk/python), its only dependency
python sim.py --backfill 24         # 24 hours of history, then a reading every 10 s until Ctrl+C
```

Or in a container, without installing anything on the host:

```bash
./setup.sh
SIM_USER=$(id -u):$(id -g) BACKFILL_HOURS=24 docker compose up --build
```

The container runs as you (`SIM_USER`, default `1000:1000`), so it can read the token files, and joins the stack's `meteorcloud`
network, where the data API is `http://data-api:8082`.

`setup.sh` is safe to run again: it reuses the application and keeps existing token files. Delete a
file to get a new credential for that device. Credentials expire after 7 days; delete `tokens/`
and run it again. Tokens are written only to their files and never printed. `tokens/` is ignored by
git, and the Docker build never sees it.

### Settings

| Variable or option | Default | Meaning |
| --- | --- | --- |
| `API` | `http://localhost:8000/api/v1` | Control plane, for `setup.sh` |
| `TOKEN` | log in as `owner@example.com` / `dev-password-123` | A user access token for `setup.sh` (or set `EMAIL` and `PASSWORD`) |
| `ORG` | the user's first organization | Organization id for `setup.sh` |
| `DEVICES` | `5` | How many devices `setup.sh` takes |
| `METEORCLOUD_ENDPOINT` | `http://localhost:8082` | The data API, which is where the SDK talks. In Compose it listens on 8082 (`DATA_API_PORT`); 8081 is the MQTT forwarder's health endpoint, not the data API |
| `PUBLISH_INTERVAL_SECONDS` | `10` | Time between live readings |
| `FAULT` | off | `1`: device 5 is always in fault mode |
| `--devices N` | all token files | Simulate only the first N devices (sorted by device id) |
| `--backfill HOURS` | `0` | First publish this many past hours with their own times (at most 29 days) |
| `--backfill-step SECONDS` | `60` | Spacing of the past readings |

Readings carry message ids derived from the device and the time, so running `--backfill` again
does not store the same hour twice.

## Devices

`setup.sh` uses the first five enabled devices of the organization and never makes up device ids.
`make seed` creates five (`dev-pi4-01`, `dev-orin-nano-01`, `staging-pi5-01`, `prod-nuc-01`,
`prod-thor-01`). With fewer, either:

- add devices: enroll real ones (see [docs/fleet](../../../../docs/fleet)), or create them in the
  console under **Devices → Add device**. Credentials work for any enabled device, connected or not;
- or simulate fewer: `DEVICES=3 ./setup.sh`, then `python sim.py`.

## What is simulated

Each device gets its own house, derived from its id: a room setpoint between 19 and 22 °C (rising
from device 1 to device 5), a 2 to 6 kW heat pump, a flow temperature of 35 to 55 °C, its own heat
loss, thermal mass and climate.

- The outdoor temperature follows a slow daily sine wave: coldest around 05:00 UTC, warmest
  around 17:00.
- The compressor starts when the room is 0.4 °C below the setpoint and stops 0.4 °C above it.
  While it runs, power is 2 to 6 kW (more when it is colder outside) and the flow temperature
  rises toward the device's target. While it is off, power is about 0.05 kW and the temperatures
  drift down.
- `energy_kwh` is a running counter. The three phases are whole watts that add up to `power_kw`.
- Device 5 has a fault mode, a failed circulation pump, for about 10 % of the time (always with
  `FAULT=1`): the compressor keeps running, the flow temperature climbs toward 78 °C (past 70 °C
  within about 20 minutes) and the room cools down. An alert rule such as `flow_temperature_c > 65` on `heating.metrics` catches it.

Streams:

```json
heating.metrics  {"flow_temperature_c": 38.2, "return_temperature_c": 31.9, "room_temperature_c": 20.6,
                  "outdoor_temperature_c": 2.4, "power_kw": 3.412, "energy_kwh": 2841.207, "heating": true,
                  "phases": {"l1": 1180, "l2": 1094, "l3": 1138}}
heating.events   {"type": "compressor_start"}   or   {"type": "compressor_stop"}
```

A rejected or unstored reading is logged and the simulator goes on. Ctrl+C (or `docker compose
stop`) stops every device cleanly.

## Where it shows up

Open a device in the console, tab **App data**, chart **Heating simulator · heating.metrics**: one
line per field, with `phases.l1` to `l3` and `heating` (1 on, 0 off) among them. The same list
comes from the API:

```bash
curl -s "$API/organizations/$ORG/devices/$DEVICE/app-streams?range=1h" -H "authorization: Bearer $TOKEN" | jq
```

App charts need the ClickHouse event store (`DATAPLANE_STORAGE=clickhouse`, the Compose
default). With `postgres` or `memory` storage the readings are stored and can be queried with the
SDK, but the App data tab has nothing to chart. See
[device telemetry, App data](../../../../docs/data-plane/device-telemetry.md#app-data).
