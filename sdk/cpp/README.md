# MeteorCloud SDK for C++

Publish, query, aggregate and subscribe to application data and exchange commands from C++17 programs on Linux edge devices and in the cloud. It speaks the same protocol ([data plane v1](../../contracts/data-plane-v1.md)) and passes the same [conformance cases](../conformance/README.md) as the Python, Go and TypeScript SDKs.

- C++17, Linux (x86_64, arm64 and armv7 are built and tested in CI). CMake 3.16 or newer.
- Dependencies: [libcurl](https://curl.se/libcurl/) for HTTP and TLS (CI tests 7.88 and 8.5), [nlohmann/json](https://github.com/nlohmann/json) 3.9+ for JSON. Tests use GoogleTest.

Download `meteorcloud-cpp-<version>.tar.gz` and `SHA256SUMS` from a `sdk/cpp/v<version>` [release](https://github.com/meteor-edge/meteor-cloud/releases) ([how SDKs are released](../../docs/data-plane/sdks.md#releasing-an-sdk)), or use `sdk/cpp` from a checkout:

```bash
sudo apt-get install cmake g++ libcurl4-openssl-dev nlohmann-json3-dev   # Debian, Ubuntu, Raspberry Pi OS
sha256sum -c SHA256SUMS && tar -xzf meteorcloud-cpp-0.1.0.tar.gz        # or: cd into a checkout and use sdk/cpp
cmake -S meteorcloud-cpp-0.1.0 -B build/cpp -DCMAKE_BUILD_TYPE=Release -DMETEORCLOUD_BUILD_TESTS=OFF
cmake --build build/cpp -j && sudo cmake --install build/cpp
```

Then in your project's `CMakeLists.txt`:

```cmake
find_package(meteorcloud 0.1 REQUIRED)   # or add_subdirectory() on a copy of sdk/cpp
target_link_libraries(app PRIVATE meteorcloud::meteorcloud)
```

## Quick start

```cpp
#include <meteorcloud/meteorcloud.hpp>

int main() {
  auto client = meteorcloud::Client::from_env();  // METEORCLOUD_ENDPOINT, METEORCLOUD_TOKEN_FILE, ...
  client.telemetry().publish("heating.metrics", {{"temperature_c", 21.5}});
}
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

Or fill a `meteorcloud::Config` (`endpoint`, `token_file`, `timeout`, `retry_time`, ...) and pass it to `Client`. `Config::from_map` reads the same names from a map. A second argument, a `meteorcloud::Logger`, sends retry warnings somewhere other than stderr (`silent_logger()` drops them).

One `Client` per process is enough: it is safe to use from several threads and reuses connections. Calls block; each throws a `meteorcloud::Error` subclass when it fails.

## Publish

```cpp
// data is a JSON object (no NaN or infinity).
auto res = client.telemetry().publish("heating.metrics", reading);

// Own id (safe to repeat after a crash), time, sequence number or type:
meteorcloud::PublishOptions o;
o.type = "compressor_start";
o.time = at;
o.id = "dev-1:" + meteorcloud::format_time(at);
client.events().publish("heating.events", {{"type", "compressor_start"}}, o);

// Many at once, 500 per request; one result per message, check r.ok():
std::vector<meteorcloud::Message> batch(readings.size());
for (std::size_t i = 0; i < readings.size(); i++) batch[i].data = readings[i];
auto results = client.telemetry().publish_many("heating.metrics", batch);
```

`telemetry()`, `events()` and `inference()` are the three kinds of data; they behave the same. `publish` returns once the message is durably stored (`stored`) or queued (`accepted`); both are success, and a rejected message throws `PublishError`. Without an `id` the SDK generates a UUIDv7 before the first try and reuses it for its retries, so a retry is reported `duplicate`, never stored twice. `client.close()` (also from another thread) ends a call that waits to retry with `ClosedError`.

## Query and aggregate

```cpp
meteorcloud::QueryOptions q;
q.start = std::chrono::system_clock::now() - std::chrono::hours(1);
q.device_id = "dev-1";
q.where = {{"heating", true}};
auto page = client.telemetry().query("heating.metrics", q);
q.cursor = page.next_cursor;  // empty on the last page
auto next = client.telemetry().query("heating.metrics", q);

client.telemetry().query_all("heating.metrics", [](const meteorcloud::Event& ev) {
  std::cout << meteorcloud::format_time(ev.time) << " " << ev.data["room_temperature_c"] << "\n";
  return true;  // false stops
});

meteorcloud::AggregateOptions a;
a.field = "room_temperature_c";
a.function = "avg";
a.bucket = "5m";
auto buckets = client.telemetry().aggregate("heating.metrics", a);
```

Events have `id, stream, kind, type, time, seq, device_id, application, environment, data` (`data` is the published object; a missing `device_id` or `environment` is an empty string).

## Live data

```cpp
meteorcloud::SubscribeOptions o;
o.device_id = "dev-1";
auto sub = client.telemetry().subscribe("heating.*", o);  // PermissionDeniedError when not allowed
while (auto ev = sub.next(std::chrono::seconds(30))) {      // nullopt after 30 s without an event
  std::cout << ev->device_id << " " << ev->stream << " " << ev->data << "\n";
}
sub.close();  // or let it go out of scope
```

`*` matches one name segment, a trailing `**` one or more. All subscriptions share one WebSocket, run by a background thread, which reconnects with backoff and subscribes again by itself; after close 4401 it reads the token file again first. Events published while it was down are not replayed: read them with `query`. Each subscription buffers `subscription_buffer` events (1000); when the buffer is full the SDK stops reading instead of dropping. While it is full the other subscriptions and commands of the client wait too, so read every subscription promptly. A reader that stays too slow is disconnected by MeteorCloud (4008), and the SDK reconnects. A refusal after a reconnect (the permission was removed) ends the subscription: `next` throws that error after the buffered events.

The WebSocket client is built in (`src/ws.cpp`, RFC 6455 over libcurl's connect-only mode), so TLS, `METEORCLOUD_CA_FILE` and proxies behave as for every other request and no WebSocket library is needed.

## Commands

```cpp
// Send and wait for the result (throws CommandError unless it SUCCEEDED):
meteorcloud::CallOptions o;
o.timeout = std::chrono::seconds(30);
meteorcloud::Json result = client.commands().call("thermostat", "set_setpoint", {{"setpoint_c", 21}}, o);

// Or in two steps:
meteorcloud::SendOptions s;
s.device_id = "dev-1";
auto cmd = client.commands().send("thermostat", "set_setpoint", {{"setpoint_c", 21}}, s);
auto done = client.commands().wait(cmd.id, std::chrono::seconds(60));  // CommandTimeoutError after 60 s

// Handle commands sent to this application (it needs receive_commands):
client.commands().handle("set_setpoint", [](const meteorcloud::Command& cmd) -> meteorcloud::Json {
  auto c = cmd.payload.find("setpoint_c");
  if (c == cmd.payload.end() || !c->is_number()) throw std::invalid_argument("setpoint_c must be a number");  // FAILED with this text
  return {{"setpoint_c", *c}};  // the command result
});
client.run();  // handles commands until Ctrl+C or SIGTERM, then closes the client
// or client.start() to handle them in the background while this thread does other work
```

Handlers get commands over the live connection, which `start()` and `run()` open; while it is down they poll `GET /v1/commands/pending` every `config.poll_interval` (2 s). The SDK acknowledges `received` before a handler runs and `succeeded` or `failed` after it. A command can be delivered more than once, so handlers must be safe to repeat; a command that already finished in this process is acknowledged again without running twice. When the answer to `received` shows the command already moved on (an instance is executing or finished it, or it timed out), the handler does not run. Without a `device_id`, any instance of the application may take the command, and instances that poll at the same moment may each run it: target one device, or make the handler safe to run twice. Up to 8 handlers run at once, each on its own thread. `close()` stops taking commands and gives running handlers 10 s to finish (they can still use the client, and `commands().closing()` tells them to hurry); it returns once they have.

## Errors

Every error is a `meteorcloud::Error` with the service's `code()`, the HTTP `status()` and a `kind()`. Catch a subclass:

| Class | When |
| --- | --- |
| `ConfigurationError` | Endpoint or token missing, malformed or unreadable |
| `AuthenticationError` | Token invalid, expired or revoked (401) |
| `PermissionDeniedError` | Not allowed on this stream or command (403) |
| `ValidationError` | Refused as invalid; repeating it will not help (400, 413) |
| `NotFoundError` | 404 |
| `RateLimitedError` | 429 until the retry time ran out |
| `UnavailableError` | Unreachable, 5xx or 503 until the retry time ran out. Publishing again is safe |
| `PublishError` | One message rejected; `code()` says why |
| `CommandError`, `CommandTimeoutError` | A command did not succeed (`code()` is `failed` or `timeout`, `command()` holds it), or waiting for it ran out of time |
| `ClosedError` | The client was closed |

Network errors, 429, 502, 503 and 504 are retried with exponential backoff and full jitter, honouring `Retry-After` (at most 30 s), until the retry time runs out. A 401 right after the token was loaded or changed is retried for up to 15 s, because a new token can take a moment to reach the data plane.

## Examples

- [`examples/heating-sim`](examples/heating-sim/README.md): the C++ version of the Python heating simulator, heat pumps publishing `heating.metrics` and `heating.events` so the console's App data charts can be checked.
- [`examples/thermostat`](examples/thermostat/main.cpp): subscribes to `heating.metrics` live and answers `set_setpoint` commands.

## Tests

```bash
make sdk-cpp-test               # build with -Werror, unit tests, example tests, integration tests against the real data plane (needs Go and libgtest-dev)
make sdk-conformance SDKS=cpp   # the shared conformance cases
```

`METEORCLOUD_DATAPLANE_BIN` points the integration tests at a built data plane; `METEORCLOUD_SKIP_INTEGRATION=1` skips them.
