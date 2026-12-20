import { PublishError, UnavailableError, ValidationError } from "./errors.js";
import { messageId } from "./ids.js";
import { eventFromWire, type Bucket, type Event, type Message, type Page, type PublishResult } from "./models.js";
import type { Live, SubscribeOptions, Subscription } from "./live.js";
import type { Query, Transport } from "./transport.js";

/** Most messages in one publish request; publishMany splits longer lists. */
export const MAX_BATCH = 500;

export interface CallOptions {
  /** Ends the call early, also while it waits to retry. */
  signal?: AbortSignal;
}

export interface PublishOptions extends CallOptions, Omit<Message, "data"> {}

export interface Filters {
  start?: Date | string;
  end?: Date | string;
  deviceId?: string;
  application?: string;
  /** Equality filters on data fields, e.g. `{ heating: true }`. */
  where?: Record<string, unknown>;
}

export interface QueryOptions extends Filters, CallOptions {
  /** Events per page (default 100, at most 1000). */
  limit?: number;
  order?: "asc" | "desc";
  cursor?: string;
}

export interface QueryAllOptions extends Filters, CallOptions {
  /** Events per request (default 500). */
  pageSize?: number;
  order?: "asc" | "desc";
  /** Stop after this many events. */
  maxEvents?: number;
}

export interface AggregateOptions extends Filters, CallOptions {
  /** Numeric data field; not needed for count. */
  field?: string;
  /** avg (default), min, max, sum or count. */
  function?: "avg" | "min" | "max" | "sum" | "count";
  /** Bucket width such as 1m (default), 5m, 1h, 1d. */
  bucket?: string;
}

interface WireMessage {
  id: string;
  kind: string;
  stream: string;
  data: unknown;
  time?: string;
  seq?: number;
  type?: string;
}

/** Internal view of the client the streams need. */
export interface StreamsHost {
  readonly http: Transport;
  readonly live: Live;
  checkOpen(): void;
}

function formatTime(t: Date | string, name: string): string {
  const d = t instanceof Date ? t : new Date(t);
  if (Number.isNaN(d.getTime())) throw new ValidationError(`${name} is not a valid time`, { code: "invalid_parameter" });
  return d.toISOString();
}

/** Checks that data is a JSON object without NaN or Infinity and returns it. */
export function checkData(data: unknown): unknown {
  if (data === null || typeof data !== "object" || Array.isArray(data)) {
    throw new ValidationError("data must be a JSON object", { code: "invalid_payload" });
  }
  let encoded: string;
  try {
    encoded = JSON.stringify(data, (_k, v: unknown) => {
      if (typeof v === "number" && !Number.isFinite(v)) throw new Error("NaN and Infinity are not JSON");
      if (typeof v === "bigint") throw new Error("a BigInt is not JSON");
      return v;
    });
  } catch (err) {
    throw new ValidationError(`data is not JSON serialisable: ${(err as Error).message}`, {
      code: "invalid_payload",
      cause: err,
    });
  }
  if (!encoded.startsWith("{")) throw new ValidationError("data must encode to a JSON object", { code: "invalid_payload" });
  return data;
}

/**
 * The data of one kind (telemetry, event or inference). Get it from the client:
 * `client.telemetry`, `client.events`, `client.inference`.
 */
export class Streams {
  protected readonly host: StreamsHost;
  readonly kind: string;

  constructor(host: StreamsHost, kind: string) {
    this.host = host;
    this.kind = kind;
  }

  private wire(stream: string, m: Message): WireMessage {
    if (m === null || typeof m !== "object" || !("data" in m)) {
      throw new ValidationError("each message needs data", { code: "invalid_payload" });
    }
    const w: WireMessage = { id: m.id || messageId(), kind: this.kind, stream, data: checkData(m.data) };
    if (m.time !== undefined) w.time = formatTime(m.time, "time");
    if (m.seq !== undefined) {
      if (!Number.isSafeInteger(m.seq)) throw new ValidationError("seq must be an integer", { code: "invalid_payload" });
      w.seq = m.seq;
    }
    if (m.type) w.type = m.type;
    return w;
  }

  /**
   * Publishes one message and resolves once MeteorCloud stored or accepted it.
   * The id is chosen before the first try, so a retry never stores it twice.
   * A rejected message throws {@link PublishError}.
   */
  async publish(stream: string, data: Record<string, unknown> | object, options: PublishOptions = {}): Promise<PublishResult> {
    const { signal, ...rest } = options;
    const [result] = await this.send([this.wire(stream, { ...rest, data: data as Record<string, unknown> })], signal);
    if (!result!.ok) {
      throw new PublishError(result!.errorMessage || "The message was rejected", { code: result!.errorCode ?? "" });
    }
    return result!;
  }

  /**
   * Publishes many messages, {@link MAX_BATCH} per request, and returns one result
   * per message in order. A rejected message does not throw: check `ok`.
   */
  async publishMany(stream: string, messages: Iterable<Message>, options: CallOptions = {}): Promise<PublishResult[]> {
    const wires: WireMessage[] = [];
    let i = 0;
    for (const m of messages) {
      try {
        wires.push(this.wire(stream, m));
      } catch (err) {
        if (err instanceof ValidationError) {
          throw new ValidationError(`message ${i}: ${err.message}`, { code: err.code, cause: err });
        }
        throw err;
      }
      i++;
    }
    const results: PublishResult[] = [];
    for (let start = 0; start < wires.length; start += MAX_BATCH) {
      results.push(...(await this.send(wires.slice(start, start + MAX_BATCH), options.signal)));
    }
    return results;
  }

  private async send(messages: WireMessage[], signal?: AbortSignal): Promise<PublishResult[]> {
    this.host.checkOpen();
    const answer = await this.host.http.request<{ results?: Array<Record<string, unknown>> }>(
      "POST",
      "/v1/messages",
      undefined,
      { messages },
      signal,
    );
    const list = answer?.results ?? [];
    if (list.length !== messages.length) {
      throw new UnavailableError(`MeteorCloud answered ${list.length} results for ${messages.length} messages`, {
        code: "bad_response",
      });
    }
    return list.map((r, i) => {
      const status = typeof r["status"] === "string" ? r["status"] : "";
      const error = (r["error"] ?? null) as { code?: string; message?: string } | null;
      return {
        id: typeof r["id"] === "string" && r["id"] !== "" ? r["id"] : messages[i]!.id,
        status,
        ok: status === "stored" || status === "accepted" || status === "duplicate",
        errorCode: error?.code ?? null,
        errorMessage: error?.message ?? null,
      };
    });
  }

  private filters(o: Filters): Query {
    const q: Query = { kind: this.kind };
    if (o.start !== undefined) q["start"] = formatTime(o.start, "start");
    if (o.end !== undefined) q["end"] = formatTime(o.end, "end");
    if (o.deviceId) q["device_id"] = o.deviceId;
    if (o.application) q["application"] = o.application;
    if (o.where && Object.keys(o.where).length > 0) q["filter"] = JSON.stringify(o.where);
    return q;
  }

  private path(stream: string): string {
    return `/v1/streams/${encodeURIComponent(stream)}/data`;
  }

  /** Reads one page of stored events. Pass `nextCursor` as `cursor` for the next one. */
  async query(stream: string, options: QueryOptions = {}): Promise<Page> {
    this.host.checkOpen();
    const q = this.filters(options);
    q["limit"] = String(options.limit ?? 100);
    q["order"] = options.order ?? "asc";
    if (options.cursor) q["cursor"] = options.cursor;
    const page = await this.host.http.request<{ events?: Array<Record<string, unknown>>; next_cursor?: string | null }>(
      "GET",
      this.path(stream),
      q,
      undefined,
      options.signal,
    );
    return {
      events: (page?.events ?? []).map(eventFromWire),
      nextCursor: page?.next_cursor ? page.next_cursor : null,
    };
  }

  /** Iterates every matching event, page by page: `for await (const ev of streams.queryAll(...))`. */
  async *queryAll(stream: string, options: QueryAllOptions = {}): AsyncGenerator<Event, void, undefined> {
    const { pageSize, maxEvents, ...rest } = options;
    let cursor: string | undefined;
    let n = 0;
    for (;;) {
      const page = await this.query(stream, { ...rest, limit: pageSize ?? 500, cursor });
      for (const ev of page.events) {
        yield ev;
        n++;
        if (maxEvents !== undefined && n >= maxEvents) return;
      }
      if (!page.nextCursor) return;
      cursor = page.nextCursor;
    }
  }

  /**
   * Receives messages as they are stored. `stream` may be a pattern: `*` matches
   * one name segment and a trailing `**` one or more (`energy.*`, `alerts.**`).
   * Resolves once MeteorCloud confirms the subscription; a refusal throws
   * PermissionDeniedError or ValidationError, and a refused connection
   * AuthenticationError. If MeteorCloud cannot be reached in time the
   * subscription is returned anyway and becomes active once it is.
   *
   * ```ts
   * const sub = await client.telemetry.subscribe("heating.*", { deviceId: "dev-1" });
   * for await (const ev of sub) console.log(ev.data);
   * ```
   */
  async subscribe(stream: string, options: SubscribeOptions = {}): Promise<Subscription> {
    this.host.checkOpen();
    return this.host.live.subscribe(this.kind, stream, options);
  }

  /** Aggregates a field over time buckets. Empty buckets are left out. */
  async aggregate(stream: string, options: AggregateOptions = {}): Promise<Bucket[]> {
    this.host.checkOpen();
    const q = this.filters(options);
    q["aggregate"] = options.function ?? "avg";
    q["bucket"] = options.bucket ?? "1m";
    if (options.field) q["field"] = options.field;
    const answer = await this.host.http.request<{ buckets?: Array<Record<string, unknown>> }>(
      "GET",
      this.path(stream),
      q,
      undefined,
      options.signal,
    );
    return (answer?.buckets ?? []).map((b) => ({
      start: new Date(String(b["start"])),
      value: typeof b["value"] === "number" ? b["value"] : null,
      count: typeof b["count"] === "number" ? b["count"] : 0,
    }));
  }
}
