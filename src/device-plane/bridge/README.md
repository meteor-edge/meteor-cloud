# MeteorHub Bridge (`meteor-bridge`)

The MeteorHub app that takes data from protocol apps on a device (ThingsBoard IoT gateway, Zigbee2MQTT, ChirpStack, your own sensors) and sends it to MeteorCloud.

```
protocol app --MQTT--> local Mosquitto --MQTT--> meteor-bridge --HTTPS--> data API --> storage, NATS, console
```

- It reads the device's **local** broker only. It never connects to NATS or to the cloud MQTT broker.
- Each profile maps one app's topics to the shared thing format, `meteor.thing/v1` ([contract](../../../contracts/data-plane-v1.md#thing-messages-meteorthingv1)). There is one stream per thing: `things.<protocol>.<thing>`.
- Messages are written to a disk spool (fsync, CRC per record) before the broker gets its acknowledgement, so nothing is lost while the device is offline or the bridge restarts. When the spool is full, the oldest data is dropped and counted.
- Ids are derived from the device and the message, so a repeat of a message with its own timestamp is a `duplicate` in the cloud, not a second row. A message without a timestamp gets the time it arrived; an MQTT redelivery of it (DUP flag, same packet id) is dropped when the bridge kept that delivery in the second before the connection dropped (its acknowledgement may not have left) and less than two minutes ago. A redelivery after a restart, or of an older delivery, is stored again with a new arrival time.
- Messages the data API rejects go to `dead-letter.jsonl` in the spool folder (capped at 16 MiB).
- The spool belongs to one endpoint and device. If its volume is reused for another one, the old spool is renamed to `spool.set-aside-<time>` and not sent.

## Profiles

| Profile | Reads | Settings |
| --- | --- | --- |
| `thingsboard-gateway` | `v1/gateway/telemetry`, `connect`, `disconnect`, `attributes`. The gateway sends nothing until its server answers `getSessionLimits`, so the bridge answers it on `v1/devices/me/rpc/response/<id>` (its broker login needs write access there) | `BRIDGE_THINGSBOARD_GATEWAY_PROTOCOL` (default `modbus`) |
| `zigbee2mqtt` | `zigbee2mqtt/<name>` (JSON output), `<name>/availability`, `bridge/devices` (names to IEEE addresses) and `bridge/event` (joined, left, interviewed). The thing key is `zigbee:<IEEE address>`, so renaming a device keeps its stream; a group has no address, its key is `zigbee:<group name>`. The bridge asks the broker for the device list at every connect; readings that come before it wait in memory (up to 5000) and are sent after it. Other `bridge/*` topics and `set`/`get` requests are ignored | `BRIDGE_ZIGBEE2MQTT_BASE_TOPIC` (default `zigbee2mqtt`) |
| `zwave-js-ui` | `zwave/<node>/<cc>/<endpoint>/<property>[/<key>]` with ValueID payloads; a value is named `<command class>_<property>[_<key>][_<endpoint>]`, with its unit, `<node>/status` (alive, dead) and `<node>/nodeinfo` (name, product). The thing key is `zwave:<node id>`; node ids belong to one Z-Wave network, so a stick with another network continues the streams of the old one's nodes. `_CLIENTS`, `_EVENTS`, `lastActive` and `set` are ignored | `BRIDGE_ZWAVE_JS_UI_PREFIX` (default `zwave`) |
| `chirpstack` | `application/+/device/+/event/up`, `join` and `status` (ChirpStack v4, JSON). The thing key is `lorawan:<DevEUI>`; values are what the device profile's decoder returned (else the raw payload as `data` with `f_port`), radio details (best gateway, RSSI, SNR, frame counter, data rate) in `data.link`, battery level from status (none on external power) | none |
| `telegraf` | `telegraf/#`: Telegraf's MQTT output with `data_format = "json"` and `json_timestamp_units = "1ms"`, one metric per message. The tags `meteor_protocol` and `meteor_thing` (set by the MeteorHub configuration) name the thing, else it is `telegraf:<metric>`. Fields are the values, named `<metric>_<field>` unless the metric is named after the protocol (`opcua`); OPC UA readings whose `Quality` is not good are dropped (another metric keeps a field of that name) | none |
| `generic-json` | Any JSON topics you map | `BRIDGE_GENERIC_JSON_MAPPINGS` (JSON list) or `BRIDGE_GENERIC_JSON_FILE` |

A new profile is one Go file in `internal/profile/` plus a folder of golden files in `testdata/<profile>/<case>/` (`input.jsonl`, `want.jsonl`, optional `config.json`). Regenerate the expected output with `go test ./internal/profile -update` and review the diff.

A change to the bridge also needs a higher `version` in `src/control-plane/app/hub/catalog/meteor-bridge/app.toml`: only then are devices that already run it offered the update.

## Settings (environment)

| Variable | Default | Meaning |
| --- | --- | --- |
| `BRIDGE_PROFILES` | (required) | Comma-separated profiles |
| `BRIDGE_MQTT_URL` | `mqtt://mosquitto:1883` | Local broker |
| `BRIDGE_MQTT_USERNAME`, `BRIDGE_MQTT_PASSWORD` | | Local broker login |
| `BRIDGE_MQTT_CLIENT_ID` | `meteor-bridge` | Persistent session (kept 24 h), so messages wait while the bridge is down |
| `BRIDGE_SPOOL_DIR` | `/var/lib/meteor-bridge` | Spool and dead letters; mount a volume |
| `BRIDGE_SPOOL_MAX_MB` | `512` | Spool size limit |
| `BRIDGE_STATUS_SECONDS` | `60` | `bridge.status` interval, `0` turns it off |
| `BRIDGE_HEALTH_ADDR` | `:8080` | `/healthz` and `/status` (never publish this port) |
| `METEORCLOUD_ENDPOINT` | (required) | Data API base URL |
| `METEORCLOUD_TOKEN_FILE` | `/run/secrets/meteorcloud-token` | Application token, re-read on every upload, so rotation needs no restart. `METEORCLOUD_TOKEN` is the fallback |
| `METEORCLOUD_CA_FILE` | | Extra CA for a private data API |
| `METEORCLOUD_DEVICE_ID` | set by the agent | Goes into every message id, so two gateways never share one |
| `METEORCLOUD_ALLOW_INSECURE` | `false` | `true` allows `http://` to a public address (the token would travel unencrypted) |

## Tests

`make bridge-test` (gofmt, vet, race tests). With a local broker, `BRIDGE_TEST_MQTT_URL=mqtt://127.0.0.1:1883` adds the real-broker test (unacknowledged messages come back after a reconnect). No hardware is needed: profiles are tested with recorded payloads.
