// Drives the TypeScript SDK through the shared conformance cases
// (sdk/conformance). The harness starts it with a resolved case file and a
// result path; it writes what each step returned and the harness compares.
//
//   node build/conformance/runner.js --capabilities
//   node build/conformance/runner.js <case.json> <result.json>
import { readFileSync, writeFileSync } from "node:fs";
import {
  AuthenticationError,
  ClosedError,
  ConfigurationError,
  configFromEnv,
  MeteorCloud,
  MeteorCloudError,
  NotFoundError,
  PermissionDeniedError,
  PublishError,
  RateLimitedError,
  UnavailableError,
  ValidationError,
  type Event,
  type Logger,
  type Message,
  type Streams,
} from "../src/index.js";

export type Step = Record<string, unknown>;
export type Outcome = Record<string, unknown>;

interface ClientSpec {
  endpoint: string;
  token?: string;
  token_file?: string;
  retry_time: number;
  timeout: number;
  buffer?: number;
  poll_interval?: number;
}

export class Unsupported extends Error {}

const errorClasses: Array<[new (...args: never[]) => Error, string]> = [
  [ConfigurationError, "configuration"],
  [AuthenticationError, "authentication"],
  [PermissionDeniedError, "permission"],
  [ValidationError, "validation"],
  [NotFoundError, "not_found"],
  [RateLimitedError, "rate_limited"],
  [UnavailableError, "unavailable"],
  [PublishError, "publish"],
  [ClosedError, "closed"],
];

/** Later parts of the SDK register more classes and ops here. */
export const extraErrorClasses: Array<[new (...args: never[]) => Error, string]> = [];
export const extraOps: Record<string, (r: Runner, s: Step, outcome: Outcome) => Promise<unknown>> = {};
export const capabilities: string[] = [];

export function errorOf(err: unknown): Outcome {
  let cls = "other";
  for (const [type, name] of [...extraErrorClasses, ...errorClasses]) {
    if (err instanceof type) {
      cls = name;
      break;
    }
  }
  if (cls === "other" && err instanceof Error && (err.name === "TimeoutError" || err.name === "AbortError")) cls = "timeout";
  const code = err instanceof MeteorCloudError ? err.code : "";
  return { class: cls, code, message: err instanceof Error ? err.message : String(err) };
}

const str = (s: Step, k: string): string | undefined => (typeof s[k] === "string" ? (s[k] as string) : undefined);
const num = (s: Step, k: string): number | undefined => (typeof s[k] === "number" ? (s[k] as number) : undefined);

export function eventMap(e: Event): Outcome {
  const m: Outcome = {
    id: e.id,
    stream: e.stream,
    kind: e.kind,
    type: e.type,
    data: e.data,
    application: e.application || null,
    device_id: e.deviceId,
    environment: e.environment,
    organization_id: e.organizationId,
    time: e.time.toISOString(),
  };
  if (e.seq !== null) m["seq"] = e.seq;
  return m;
}

function messageOf(s: Step): Message {
  const m: Message = { data: s["data"] as Record<string, unknown> };
  if (str(s, "id")) m.id = str(s, "id");
  if (str(s, "time")) m.time = str(s, "time");
  if (num(s, "seq") !== undefined) m.seq = num(s, "seq");
  if (str(s, "type")) m.type = str(s, "type");
  return m;
}

function filters(s: Step) {
  return {
    start: str(s, "start"),
    end: str(s, "end"),
    deviceId: str(s, "device_id"),
    application: str(s, "application"),
    where: s["where"] as Record<string, unknown> | undefined,
  };
}

const warnLogger: Logger = {
  debug() {},
  info() {},
  warn: (m, f) => process.stderr.write(`warn: ${m} ${JSON.stringify(f ?? {})}\n`),
  error: (m, f) => process.stderr.write(`error: ${m} ${JSON.stringify(f ?? {})}\n`),
};

export class Runner {
  readonly clients = new Map<string, MeteorCloud>();
  lastCursor: string | null = null;
  lastCommand = "";
  readonly control: string;
  readonly specs: Record<string, ClientSpec>;

  constructor(control: string, specs: Record<string, ClientSpec>) {
    this.control = control;
    this.specs = specs;
  }

  client(name: string): MeteorCloud {
    const existing = this.clients.get(name);
    if (existing) return existing;
    const spec = this.specs[name];
    if (!spec) throw new Error(`unknown client ${name}`);
    const c = new MeteorCloud(
      {
        endpoint: spec.endpoint,
        token: spec.token,
        tokenFile: spec.token_file,
        retryTimeSeconds: spec.retry_time,
        timeoutSeconds: spec.timeout,
        subscriptionBuffer: spec.buffer,
      },
      { logger: warnLogger },
    );
    this.clients.set(name, c);
    return c;
  }

  streams(s: Step): Streams {
    const c = this.client(str(s, "client") ?? "");
    if (s["kind"] === "event") return c.events;
    if (s["kind"] === "inference") return c.inference;
    return c.telemetry;
  }

  async run(steps: Step[]): Promise<Outcome[]> {
    const out: Outcome[] = [];
    for (const s of steps) out.push(await this.runStep(s));
    return out;
  }

  async runStep(s: Step): Promise<Outcome> {
    const outcome: Outcome = { op: s["op"] };
    const start = performance.now();
    try {
      outcome["value"] = (await this.op(s, outcome)) ?? null;
    } catch (err) {
      if (err instanceof Unsupported) {
        outcome["error"] = { class: "unsupported", code: err.message, message: "op not supported" };
      } else {
        outcome["error"] = errorOf(err);
      }
    }
    outcome["elapsed_ms"] = Math.round(performance.now() - start);
    return outcome;
  }

  async op(s: Step, outcome: Outcome): Promise<unknown> {
    switch (s["op"]) {
      case "configure": {
        const env: Record<string, string> = {};
        for (const [k, v] of Object.entries((s["env"] ?? {}) as Record<string, unknown>)) env[k] = String(v);
        const cfg = configFromEnv(env);
        return {
          endpoint: cfg.endpoint,
          token_file: cfg.tokenFile || null,
          has_token: cfg.token !== "",
          timeout: cfg.timeoutSeconds,
          retry_time: cfg.retryTimeSeconds,
          allow_insecure: cfg.allowInsecure,
        };
      }
      case "whoami": {
        const me = await this.client(str(s, "client") ?? "").whoami();
        return {
          organization_id: me.organizationId,
          application: me.application,
          application_id: me.applicationId,
          environment: me.environment,
          device_id: me.deviceId,
          permissions: {
            publish: me.permissions.publish,
            subscribe: me.permissions.subscribe,
            read: me.permissions.read,
            receive_commands: me.permissions.receiveCommands,
            send_commands: me.permissions.sendCommands,
          },
        };
      }
      case "publish": {
        const m = messageOf(s);
        const { data, ...opts } = m;
        const res = await this.streams(s).publish(str(s, "stream") ?? "", data, opts);
        return { id: res.id, status: res.status };
      }
      case "publish_many": {
        const msgs: Message[] = [];
        const gen = s["generate"] as { count: number; data?: Record<string, unknown> } | undefined;
        if (gen) for (let i = 0; i < gen.count; i++) msgs.push({ data: { ...(gen.data ?? {}), i } });
        for (const it of (s["items"] ?? []) as Array<Record<string, unknown>>) msgs.push({ data: it });
        for (const it of (s["messages"] ?? []) as Step[]) msgs.push(messageOf(it));
        const results = await this.streams(s).publishMany(str(s, "stream") ?? "", msgs);
        const statuses: Record<string, number> = {};
        for (const r of results) statuses[r.status] = (statuses[r.status] ?? 0) + 1;
        return {
          count: results.length,
          statuses,
          results: results.map((r) => ({ id: r.id, status: r.status, error_code: r.errorCode })),
        };
      }
      case "query": {
        let cursor = str(s, "cursor");
        if (cursor === "$last") cursor = this.lastCursor ?? undefined;
        const page = await this.streams(s).query(str(s, "stream") ?? "", {
          ...filters(s),
          limit: num(s, "limit"),
          order: str(s, "order") as "asc" | "desc" | undefined,
          cursor,
        });
        this.lastCursor = page.nextCursor;
        return { events: page.events.map(eventMap), next_cursor: page.nextCursor };
      }
      case "query_all": {
        const events: Outcome[] = [];
        for await (const ev of this.streams(s).queryAll(str(s, "stream") ?? "", {
          ...filters(s),
          pageSize: num(s, "page_size"),
          order: str(s, "order") as "asc" | "desc" | undefined,
          maxEvents: num(s, "max_events"),
        })) {
          events.push(eventMap(ev));
        }
        return { events };
      }
      case "aggregate": {
        const buckets = await this.streams(s).aggregate(str(s, "stream") ?? "", {
          ...filters(s),
          field: str(s, "field"),
          function: str(s, "function") as "avg" | undefined,
          bucket: str(s, "bucket"),
        });
        return { buckets: buckets.map((b) => ({ start: b.start.toISOString(), value: b.value, count: b.count })) };
      }
      case "harness": {
        const res = await fetch(`${this.control}/action`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ action: s["action"], client: s["client"], content: s["content"] ?? "" }),
        });
        const text = await res.text();
        if (res.status !== 200) throw new Error(`harness action: ${text}`);
        return text ? JSON.parse(text) : null;
      }
      case "sleep":
        await new Promise((r) => setTimeout(r, num(s, "ms") ?? 0));
        return null;
      case "close": {
        const name = str(s, "client") ?? "";
        const c = this.clients.get(name);
        if (c) {
          await c.close();
          this.clients.delete(name);
        }
        return null;
      }
    }
    const fn = extraOps[String(s["op"])];
    if (!fn) throw new Unsupported(String(s["op"]));
    return fn(this, s, outcome);
  }
}

export async function main(argv: string[]): Promise<number> {
  if (argv.length === 1 && argv[0] === "--capabilities") {
    process.stdout.write(JSON.stringify(capabilities) + "\n");
    return 0;
  }
  if (argv.length !== 2) {
    process.stderr.write("usage: runner --capabilities | <case.json> <result.json>\n");
    return 2;
  }
  const c = JSON.parse(readFileSync(argv[0]!, "utf8")) as {
    context: { control: string; clients: Record<string, ClientSpec> };
    steps: Step[];
  };
  const r = new Runner(c.context.control, c.context.clients);
  const steps = await r.run(c.steps);
  for (const cl of r.clients.values()) await cl.close();
  writeFileSync(argv[1]!, JSON.stringify({ steps }), { mode: 0o600 });
  return 0;
}
