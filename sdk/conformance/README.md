# SDK conformance suite

One set of cases that every MeteorCloud SDK (Python, Go, TypeScript, C++) must pass, so they behave the same. The cases describe behaviour from [contracts/data-plane-v1.md](../../contracts/data-plane-v1.md): configuration, token files, publish and retries, errors, query, live subscriptions and commands.

```bash
make sdk-conformance              # every SDK that has a runner
make sdk-conformance SDKS=python  # one SDK
```

By hand:

```bash
(cd src/data-plane/go && go build -o /tmp/dataplane ./cmd/dataplane)
cd sdk/conformance && go run ./cmd/conformance -dataplane /tmp/dataplane \
  -runner "python ../python/tests/conformance_runner.py" [-run 'retry_.*'] [-v] [-keep] [-require-all]
```

## How it works

```
cases/*.json ──> harness (Go) ──> backend: fake server   (scripted failures)
                     │                     real data plane (memory storage, behind a recording proxy)
                     │
                     └──> runner of one SDK  <case.json> <result.json>
                              drives the SDK, writes what each step returned
harness: compares the outcomes with the expectations and checks the requests the backend saw
```

All comparison happens in the harness, so a runner is a thin driver and every SDK is judged by the same rules.

## Case format

```json
{
  "name": "retry_503_retry_after",
  "description": "503 with Retry-After 2 waits 2 s, then the retry carries the same ids.",
  "server": "fake",
  "requires": ["live"],
  "clients": {"app": {"app": "app", "retry_time": 5}},
  "fake": {"http": [...], "ws": [[...], [...]]},
  "steps": [{"op": "publish", "client": "app", "stream": "heating.metrics", "data": {"t": 21.5},
             "expect": {"value": {"status": "stored"}, "elapsed_ms": {"$gte": 1900}}}],
  "requests": [{"method": "POST", "path": "/v1/messages", "same_message_ids": true}]
}
```

| Field | Meaning |
| --- | --- |
| `server` | `fake`, `real` or `none` (configuration only) |
| `requires` | Runner capabilities: `commands` (send, get, wait, call, handle), `live` (subscribe), `ws_commands` (commands delivered over the WebSocket). Cases a runner cannot run are skipped; `-require-all` (what `make sdk-conformance` passes) turns a skip into a failure, so CI cannot stay green on a partial run |
| `apps` | Real server only: applications with `publish`, `subscribe`, `read`, `receive_commands`, `send_commands`; `"org": "other"` for a second organization |
| `clients` | Name to `{app, device_id?, environment?, token_file?, retry_time? (5), timeout? (5), buffer?, poll_interval?}` |
| `fake.http` | Rules tried in order: `{method, path ("*" suffix = prefix), query? ("" = absent), times?, status?, headers?, body?, publish? (answer every message with this status), drop? (reset the connection), delay_ms?}` |
| `fake.ws` | One script per WebSocket connection: `send` (frame; `"$sub"` is the last subscription id), `await` (a client op) with optional `reply: "subscribed"`, `sleep_ms`, `rotate_token` (client), `close` (code), `refuse` (HTTP status, first action only). After the script the connection stays open |
| `steps[].expect` | `value` (matcher), `error` (`{class, code?}`), `elapsed_ms` (matcher). Without `error`, the step must succeed |
| `requests` | Checks on what the backend saw (below) |

Placeholders, resolved by the harness before the runner sees the case: `$now`, `$now-10m`, `$now+30s` (units `ms s m h d`, one fixed time per run), `$token:<client>` and `$token:<client>#2` (a client's first or second token), `$endpoint`.

Matchers: an object matches when every expected key matches (extra keys are fine, `null` matches a missing key); arrays match element by element. Objects whose keys all start with `$` are operators: `$len`, `$gte`, `$lte`, `$gt`, `$lt`, `$exists`, `$pattern`, `$oneOf`, `$each`, `$contains`, `$sum` (`{"$sum": {"count": 5}}` over an array), `$not`.

Request checks select by `method` and `path` (`"WS"` selects frames the client sent on the WebSocket; `GET /v1/stream` selects upgrades) and apply: `count` (`{min, max}`), `bodies` (`equals` or ordered `subsequence`), `queries` (per request), `same_message_ids`, `message_id_pattern`, `batch_sizes`, `gap` (`{between: [i, j], min_ms, max_ms}`), `tokens` (distinct bearer tokens in order), `header` (`{name, pattern}`).

## Runner protocol

A runner is a program of the SDK being tested.

- `runner --capabilities` prints a JSON list, e.g. `["commands", "live", "ws_commands"]`.
- `runner <case.json> <result.json>` runs the steps and writes `{"steps": [outcome, ...]}`.

The case file it gets has `context` (`endpoint`, `control` URL, `clients` with `endpoint`, `token` or `token_file`, `retry_time`, `timeout`, `buffer?`, `poll_interval?`) and `steps` without expectations. Each outcome is `{"op", "value"?, "error"?: {"class", "code", "message"}, "elapsed_ms", "during"?: [outcomes]}`. Error classes: `configuration`, `authentication`, `permission`, `validation`, `not_found`, `rate_limited`, `unavailable`, `publish`, `command`, `command_timeout`, `closed`, `timeout`, `unsupported`, `other`.

| Op | Input | Value |
| --- | --- | --- |
| `configure` | `env` (map) | `{endpoint, token_file, has_token, timeout, retry_time, allow_insecure}` from the SDK's from-env |
| `whoami` | `client` | `{organization_id, application, application_id, environment, device_id, permissions}` |
| `publish` | `client, kind? (telemetry), stream, data, id?, time?, seq?, type?` | `{id, status}` |
| `publish_many` | `client, kind?, stream, items? (data list), messages? (with own id/time/seq/type), generate? {count, data}` (each generated item is data plus `"i": index`) | `{count, statuses: {status: n}, results: [{id, status, error_code}]}` |
| `query` | `client, kind?, stream, limit?, order?, start?, end?, device_id?, application?, where?, cursor?` (`"$last"` = previous query's next_cursor) | `{events, next_cursor}` |
| `query_all` | as query plus `page_size?, max_events?` | `{events}` |
| `aggregate` | `client, kind?, stream, field?, function?, bucket?, start?, end?, where?` | `{buckets: [{start, value, count}]}` |
| `subscribe` | `client, kind?, stream, device_id?, application?, count (1), timeout_ms (5000), read_delay_ms?, hold_ms?, during?` | `{events}`: subscribe and wait for the confirmation, run `during`, collect up to `count` events, close |
| `send_command` | `client, application, name, payload?, device_id?, timeout_s?, expires_in_s?, max_attempts?, idempotency_key?` | command |
| `get_command`, `wait_command` | `client, id? ("$last" = last sent), timeout_ms?` | command |
| `call_command` | `client, application, name, payload?, device_id?, timeout_s?` | `{result}` |
| `handle_commands` | `client, handlers: {name: {result? \| echo? \| fail?, sleep_ms?}}, count (1), timeout_ms (5000), hold_ms?, during?` | `{calls: [{name, id, payload}]}`: start handling, run `during`, wait for `count` handler calls, then close the client |
| `harness` | `action` (`rotate_token`, `revoke_token`, `remove_token_file`, `restore_token_file`, `write_token_file`), `client`, `content?` | POST it to `{control}/action` |
| `sleep`, `close` | `ms`; `client` | null |

Events are `{id, stream, kind, type, data, application, device_id, environment, organization_id, seq, time}`; commands are `{id, name, payload, state, application, device_id, result, error, attempts}`.

## Adding a case

Write a JSON file in `cases/`, run it against the Python runner (`-run <name>`), and make sure it fails when the behaviour is broken. A new op needs the table above and every runner.
