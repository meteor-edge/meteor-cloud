# MeteorCloud SDK for TypeScript and Node.js

Publish, query, aggregate and subscribe to application data and exchange commands from Node.js programs on edge devices and in the cloud. It speaks the same protocol ([data plane v1](../../contracts/data-plane-v1.md)) and passes the same [conformance cases](../conformance/README.md) as the Python and Go SDKs.

- Package `@meteorcloud/sdk`, ES module with type definitions, Node.js 22 or newer.
- No runtime dependencies: only the Node.js standard library.

```bash
npm install @meteorcloud/sdk
```

Releases are tags `sdk/typescript/v<version>`, published to npm with provenance ([how SDKs are released](../../docs/data-plane/sdks.md#releasing-an-sdk)). Before the first one is out, build from a checkout: `cd sdk/typescript && npm ci && npm run build && npm pack`, then `npm install ./meteorcloud-sdk-0.1.0.tgz` in your project.

## Quick start

```ts
import { MeteorCloud } from "@meteorcloud/sdk";

const client = MeteorCloud.fromEnv(); // METEORCLOUD_ENDPOINT, METEORCLOUD_TOKEN_FILE, ...
await client.telemetry.publish("heating.metrics", { temperature_c: 21.5 });
await client.close();
```

On a device MeteorCloud sets the variables and mounts the token. Elsewhere set them yourself:

| Variable | Default | Meaning |
| --- | --- | --- |
| `METEORCLOUD_ENDPOINT` | required | Data API base URL. `http://` only to localhost, a private address or a single-label host, unless `METEORCLOUD_ALLOW_INSECURE=true` |
| `METEORCLOUD_TOKEN_FILE` | `/run/secrets/meteorcloud-token` | Token file. Read again when it changes, so rotation needs no restart |
| `METEORCLOUD_TOKEN` | | The token itself, instead of the file |
| `METEORCLOUD_CA_FILE` | | CA bundle for a private certificate authority |
| `METEORCLOUD_TIMEOUT` | `10` | Seconds for one HTTP request |
| `METEORCLOUD_RETRY_TIME` | `30` | Seconds a call keeps retrying network errors, 429 and 503 (`0`: no retries) |

Or pass options: `new MeteorCloud({ endpoint, tokenFile, timeoutSeconds, retryTimeSeconds })`. `MeteorCloud.fromEnv(overrides)` reads the variables and lets `overrides` win. A second argument `{ logger }` sends retry warnings somewhere other than stderr (`silentLogger` drops them).

## Publish

```ts
// data is a JSON object (no NaN or Infinity).
const res = await client.telemetry.publish("heating.metrics", reading);

// Own id (safe to repeat after a crash), time, sequence number or type:
await client.events.publish("heating.events", { type: "compressor_start" }, {
  type: "compressor_start", time: at, id: `dev-1:${at.toISOString()}`,
});

// Many at once, 500 per request; one result per message, check r.ok:
const results = await client.telemetry.publishMany("heating.metrics", readings.map((data) => ({ data })));
```

`telemetry`, `events` and `inference` are the three kinds of data; they behave the same. `publish` resolves once the message is durably stored (`stored`) or queued (`accepted`); both are success, and a rejected message throws `PublishError`. Without an `id` the SDK generates a UUIDv7 before the first try and reuses it for its retries, so a retry is reported `duplicate`, never stored twice. Every call takes an optional `signal` (an `AbortSignal`) that also ends its retries.

## Query and aggregate

```ts
const page = await client.telemetry.query("heating.metrics", {
  start: new Date(Date.now() - 3600_000), limit: 100, deviceId: "dev-1", where: { heating: true },
});
const next = await client.telemetry.query("heating.metrics", { cursor: page.nextCursor ?? undefined });

for await (const ev of client.telemetry.queryAll("heating.metrics", { deviceId: "dev-1" })) {
  console.log(ev.time, ev.data.room_temperature_c);
}

const buckets = await client.telemetry.aggregate("heating.metrics", {
  field: "room_temperature_c", function: "avg", bucket: "5m", start: new Date(Date.now() - 6 * 3600_000),
});
```

Events have `id, stream, kind, type, time, seq, deviceId, application, environment, data` (camelCase; `data` is the published object).

## Live data

```ts
const sub = await client.telemetry.subscribe("heating.*", { deviceId: "dev-1" }); // PermissionDeniedError when not allowed
for await (const ev of sub) {
  console.log(ev.deviceId, ev.stream, ev.data);
}
// or: const ev = await sub.next(AbortSignal.timeout(5000));
sub.close();
```

`*` matches one name segment, a trailing `**` one or more. All subscriptions share one WebSocket, which reconnects with backoff and subscribes again by itself; after close 4401 it reads the token file again first. Events published while it was down are not replayed: read them with `query`. Each subscription buffers `subscriptionBuffer` events (1000); when the buffer is full the SDK stops reading instead of dropping. While it is full the other subscriptions and commands of the client wait too, so read every subscription promptly. A reader that stays too slow is disconnected by MeteorCloud (4008), and the SDK reconnects. A refusal after a reconnect (the permission was removed) ends the subscription with that error.

## Commands

```ts
// Send and wait for the result:
const result = await client.commands.call("thermostat", "set_setpoint", { setpoint_c: 21 }, { timeoutSeconds: 30 });

// Or in two steps:
const cmd = await client.commands.send("thermostat", "set_setpoint", { setpoint_c: 21 }, { deviceId: "dev-1" });
const done = await client.commands.wait(cmd.id, { timeoutSeconds: 60 });

// Handle commands sent to this application (it needs receive_commands):
client.commands.handle("set_setpoint", (cmd) => {
  const c = cmd.payload["setpoint_c"];
  if (typeof c !== "number") throw new Error("setpoint_c must be a number"); // the command ends FAILED with this text
  return { setpoint_c: c }; // the command result
});
await client.run(); // handles commands until Ctrl+C (or run({ signal })), then closes the client
```

The SDK acknowledges `received` before a handler runs and `succeeded` or `failed` after it. A command can be delivered more than once, so handlers must be safe to repeat; a command that already finished in this process is acknowledged again without running twice. When the answer to `received` shows the command already moved on (an instance is executing or finished it, or it timed out), the handler does not run. Without a `deviceId`, every connected instance of the application gets the command, and instances that receive it at the same moment may each run it: target one device, or make the handler safe to run twice. Register handlers before the live connection opens (`start`, `run` or the first `subscribe`). At most 8 handlers run at once. `close` gives running handlers 10 s to finish, and they can still use the client meanwhile. `call` throws `CommandError` (code `failed` or `timeout`) when the command does not succeed, and `wait` throws `CommandTimeoutError` when it runs out of time.

## Errors

Every error is a `MeteorCloudError` with the service's `code` and the HTTP `status`. Test the class with `instanceof`:

| Class | When |
| --- | --- |
| `ConfigurationError` | Endpoint or token missing, malformed or unreadable |
| `AuthenticationError` | Token invalid, expired or revoked (401) |
| `PermissionDeniedError` | Not allowed on this stream or command (403) |
| `ValidationError` | Refused as invalid; repeating it will not help (400, 413) |
| `NotFoundError` | 404 |
| `RateLimitedError` | 429 until the retry time ran out |
| `UnavailableError` | Unreachable, 5xx or 503 until the retry time ran out. Publishing again is safe |
| `PublishError` | One message rejected; `code` says why |
| `CommandError`, `CommandTimeoutError` | A command did not succeed, or waiting for it ran out of time |
| `ClosedError` | The client or subscription was closed |

Network errors, 429, 502, 503 and 504 are retried with exponential backoff and full jitter, honouring `Retry-After` (at most 30 s), until the retry time runs out. A 401 right after the token was loaded or changed is retried for up to 15 s, because a new token can take a moment to reach the data plane.

## Examples

- [`examples/heating-sim`](examples/heating-sim): the TypeScript version of the Python heating simulator, heat pumps publishing `heating.metrics` and `heating.events` so the console's App data charts can be checked.
- [`examples/thermostat`](examples/thermostat/thermostat.ts): subscribes to `heating.metrics` live and answers `set_setpoint` commands.

The live connection uses a small built-in WebSocket client (`src/ws.ts`) instead of the Node.js global `WebSocket`, because that one cannot send the `Authorization` header, use `METEORCLOUD_CA_FILE` or report the HTTP status of a refused upgrade.

## Tests

```bash
make sdk-ts-test                       # typecheck, unit tests, integration tests against the real data plane, example tests
make sdk-conformance SDKS=typescript   # the shared conformance cases
```
