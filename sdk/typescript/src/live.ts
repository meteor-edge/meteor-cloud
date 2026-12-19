import { AuthenticationError, ClosedError, MeteorCloudError, PermissionDeniedError, ValidationError } from "./errors.js";
import type { Logger } from "./log.js";
import { eventFromWire, type Event } from "./models.js";
import { randomKey } from "./ids.js";
import type { TokenSource } from "./token.js";
import { sleep, USER_AGENT, type Transport } from "./transport.js";
import { dial, HandshakeError, type WsConnection } from "./ws.js";

// Close codes of the live connection (contracts/data-plane-v1.md).
const CLOSE_SLOW_CONSUMER = 4008;
const CLOSE_UNAUTHORIZED = 4401;
const MAX_SUBSCRIPTIONS = 64;

export interface SubscribeOptions {
  /** Only events from this device. */
  deviceId?: string;
  /** Only events from this application. */
  application?: string;
  /** Gives up waiting for the confirmation. */
  signal?: AbortSignal;
}

export interface LiveHost {
  readonly http: Transport;
  readonly tokens: TokenSource;
  readonly log: Logger;
  /** Called for each command frame. */
  onCommand(raw: Record<string, unknown>): void;
}

function subscribeError(code: string, message: string): MeteorCloudError {
  if (code === "forbidden_stream") return new PermissionDeniedError(message, { code });
  return new ValidationError(message, { code });
}

/**
 * The one WebSocket that carries subscriptions and commands. It reconnects on
 * its own and subscribes again after every reconnect. Events published while it
 * was down are not replayed; they are in history (query).
 */
export class Live {
  private readonly host: LiveHost;
  private readonly subs = new Map<string, Subscription>();
  private ws: WsConnection | undefined;
  private connected = false;
  private started = false;
  private closed = false;
  private readonly stop = new AbortController();
  private loop: Promise<void> | undefined;

  constructor(host: LiveHost) {
    this.host = host;
  }

  get isConnected(): boolean {
    return this.connected;
  }

  /** Starts the connection loop once. */
  start(): void {
    if (this.closed) throw new ClosedError("The client is closed", { code: "closed" });
    if (this.started) return;
    this.started = true;
    this.loop = this.run();
  }

  private url(): string {
    const e = this.host.http.config.endpoint;
    return (e.startsWith("https://") ? "wss://" + e.slice(8) : "ws://" + e.slice(7)) + "/v1/stream";
  }

  private async run(): Promise<void> {
    const cfg = this.host.http.config;
    let attempt = 0;
    while (!this.stop.signal.aborted) {
      const state = { attempt };
      const reason = await this.connectOnce(state);
      attempt = state.attempt;
      if (this.stop.signal.aborted) return;
      const limit = Math.min(cfg.reconnectMaxDelaySeconds * 1000, 500 * 2 ** Math.min(attempt, 16));
      const delay = (0.5 + 0.5 * Math.random()) * limit;
      attempt++;
      this.host.log.warn("live connection down, reconnecting", { reason, retry_in_ms: Math.round(delay) });
      try {
        await sleep(delay, this.stop.signal);
      } catch {
        return;
      }
    }
  }

  /** Runs one connection until it ends and says why. */
  private async connectOnce(state: { attempt: number }): Promise<string> {
    let token: string;
    try {
      token = this.host.tokens.get();
    } catch (err) {
      // No token yet (missing or empty file): a waiting subscribe learns why.
      if (err instanceof MeteorCloudError) this.refuseWaiting(err);
      return (err as Error).message;
    }
    const cfg = this.host.http.config;
    let ws: WsConnection;
    try {
      ws = await dial(this.url(), {
        headers: { Authorization: `Bearer ${token}`, "User-Agent": USER_AGENT },
        ca: this.host.http.ca,
        timeoutMs: cfg.timeoutSeconds * 1000,
        maxMessageBytes: 4 << 20,
        signal: this.stop.signal,
      });
    } catch (err) {
      if (err instanceof HandshakeError) {
        if (err.status === 401) {
          if (!this.host.tokens.refresh()) {
            this.refuseWaiting(
              new AuthenticationError("MeteorCloud refused the token for the live connection", { code: "unauthorized", status: 401 }),
            );
          }
          return "token refused";
        }
        if (err.status === 403) {
          this.refuseWaiting(new PermissionDeniedError("This application may not open a live connection", { code: "forbidden", status: 403 }));
        }
        return err.message;
      }
      return `cannot reach MeteorCloud: ${(err as Error).message}`;
    }
    if (this.stop.signal.aborted) {
      // close() ran while the upgrade finished.
      ws.close(1000, "client closing");
      return "closed";
    }
    this.ws = ws;
    // ws.gone ends a delivery that waits for a full buffer when the connection goes.
    ws.onMessage = (text) => this.dispatch(text, ws, ws.gone, state);
    if (!ws.gone.aborted) await new Promise<void>((r) => ws.gone.addEventListener("abort", () => r(), { once: true }));
    this.connected = false;
    const info = await ws.closed;
    this.ws = undefined;
    if (info.code === CLOSE_UNAUTHORIZED) {
      this.host.tokens.refresh();
      return "credential revoked or expired";
    }
    if (info.code === CLOSE_SLOW_CONSUMER) return "this application reads events too slowly; some live events were skipped";
    if (info.code === 1006) return "connection lost";
    return `closed by MeteorCloud (${info.code} ${info.reason})`;
  }

  private async dispatch(text: string, ws: WsConnection, conn: AbortSignal, state: { attempt: number }): Promise<void> {
    let frame: Record<string, unknown>;
    try {
      frame = JSON.parse(text) as Record<string, unknown>;
    } catch {
      return;
    }
    const id = typeof frame["id"] === "string" ? frame["id"] : "";
    switch (frame["type"]) {
      case "ready":
        state.attempt = 0;
        this.connected = true;
        for (const sub of this.subs.values()) ws.send(JSON.stringify(sub.frame));
        return;
      case "subscribed":
        this.subs.get(id)?.confirm(undefined);
        return;
      case "event": {
        const sub = this.subs.get(typeof frame["subscription"] === "string" ? frame["subscription"] : "");
        if (sub && frame["event"] && typeof frame["event"] === "object") {
          await sub.deliver(eventFromWire(frame["event"] as Record<string, unknown>), conn);
        }
        return;
      }
      case "command":
        if (frame["command"] && typeof frame["command"] === "object") {
          this.host.onCommand(frame["command"] as Record<string, unknown>);
        }
        return;
      case "error": {
        const err = subscribeError(String(frame["code"] ?? ""), String(frame["message"] ?? ""));
        const sub = this.subs.get(id);
        if (!sub) {
          this.host.log.error("live connection error", { code: err.code, message: err.message });
          return;
        }
        if (!sub.confirm(err)) {
          // Refused after a reconnect, e.g. the permission was removed meanwhile.
          this.subs.delete(sub.id);
          sub.fail(err);
        }
        return;
      }
    }
  }

  /**
   * Hands err to every subscribe call still waiting for its confirmation, after
   * the connection itself was refused. Confirmed subscriptions keep
   * reconnecting, so a token fixed later still works.
   */
  private refuseWaiting(err: MeteorCloudError): void {
    this.host.log.error("live connection refused", { code: err.code, status: err.status });
    for (const sub of this.subs.values()) sub.confirmWaiting(err);
  }

  add(sub: Subscription): void {
    if (this.closed) throw new ClosedError("The client is closed", { code: "closed" });
    if (this.subs.size >= MAX_SUBSCRIPTIONS) {
      throw new ValidationError(`At most ${MAX_SUBSCRIPTIONS} subscriptions per client`, { code: "too_many_subscriptions" });
    }
    this.subs.set(sub.id, sub);
    if (this.connected) this.ws?.send(JSON.stringify(sub.frame));
  }

  remove(id: string): void {
    if (!this.subs.delete(id)) return;
    if (this.connected) this.ws?.send(JSON.stringify({ op: "unsubscribe", id }));
  }

  /** Ends every subscription and the connection. */
  async close(): Promise<void> {
    if (this.closed) return;
    this.closed = true;
    const subs = [...this.subs.values()];
    this.subs.clear();
    this.ws?.close(1000, "client closing");
    for (const s of subs) s.fail(undefined);
    this.stop.abort();
    await this.loop;
  }

  /** Subscribes and waits for the confirmation (see Streams.subscribe). */
  async subscribe(kind: string, stream: string, options: SubscribeOptions): Promise<Subscription> {
    this.start();
    const cfg = this.host.http.config;
    const sub = new Subscription(this, `s-${randomKey().slice(0, 12)}`, stream, cfg.subscriptionBuffer, {
      op: "subscribe",
      id: "",
      stream,
      kind,
      device_id: options.deviceId ?? "",
      application: options.application ?? "",
    });
    const answer = sub.awaitConfirmation();
    this.add(sub);
    let timer: NodeJS.Timeout | undefined;
    const timedOut = new Promise<"timeout">((r) => (timer = setTimeout(() => r("timeout"), cfg.timeoutSeconds * 1000)));
    const aborted = new Promise<"aborted">((r) => {
      if (options.signal?.aborted) r("aborted");
      options.signal?.addEventListener("abort", () => r("aborted"), { once: true });
    });
    try {
      const result = await Promise.race([answer, timedOut, aborted]);
      if (result === "timeout") {
        // A refusal from now on ends the subscription instead.
        sub.stopWaiting();
        this.host.log.warn("subscription not confirmed yet; it becomes active when MeteorCloud is reachable", { stream });
      } else if (result === "aborted") {
        this.remove(sub.id);
        sub.fail(undefined);
        throw options.signal!.reason;
      } else if (result !== undefined) {
        this.remove(sub.id);
        sub.fail(result);
        throw result;
      }
    } finally {
      clearTimeout(timer);
    }
    return sub;
  }
}

/**
 * Events of one stream pattern as they are stored. Read it with `next()` or
 * `for await (const ev of sub)`. A full buffer makes the SDK stop reading the
 * connection, so no event is dropped by the SDK; while it is full, the other
 * subscriptions and commands of the client wait too. A reader that stays too
 * slow is disconnected by MeteorCloud (close 4008) and the SDK reconnects.
 */
export class Subscription implements AsyncIterable<Event> {
  readonly id: string;
  readonly stream: string;
  /** @internal */
  readonly frame: Record<string, unknown>;
  private readonly live: Live;
  private readonly capacity: number;
  private readonly buffer: Event[] = [];
  private readers: Array<(v: IteratorResult<Event>) => void> = [];
  private rejecters: Array<(e: unknown) => void> = [];
  private spaceWaiters: Array<() => void> = [];
  private ended = false;
  private endError: MeteorCloudError | undefined;
  private waiting: ((err: MeteorCloudError | undefined) => void) | undefined;
  private readonly doneCallbacks: Array<() => void> = [];

  /** @internal */
  constructor(live: Live, id: string, stream: string, capacity: number, frame: Record<string, unknown>) {
    this.live = live;
    this.id = id;
    this.stream = stream;
    this.capacity = capacity;
    this.frame = { ...frame, id };
  }

  /** @internal */
  awaitConfirmation(): Promise<MeteorCloudError | undefined> {
    return new Promise((r) => (this.waiting = r));
  }

  /** @internal Delivers the answer to a waiting subscribe; false when nobody waits any more. */
  confirm(err: MeteorCloudError | undefined): boolean {
    const w = this.waiting;
    if (!w) return err === undefined;
    this.waiting = undefined;
    w(err);
    return true;
  }

  /** @internal Answers a subscribe that still waits; confirmed subscriptions are left alone. */
  confirmWaiting(err: MeteorCloudError): void {
    const w = this.waiting;
    this.waiting = undefined;
    w?.(err);
  }

  /** @internal */
  stopWaiting(): void {
    this.waiting = undefined;
  }

  /** @internal Buffers an event; waits while the buffer is full. */
  async deliver(ev: Event, conn: AbortSignal): Promise<void> {
    while (!this.ended && !conn.aborted && this.buffer.length >= this.capacity && this.readers.length === 0) {
      await new Promise<void>((resolve) => {
        const done = () => {
          conn.removeEventListener("abort", done);
          resolve();
        };
        this.spaceWaiters.push(done);
        conn.addEventListener("abort", done, { once: true });
      });
    }
    // Gone while the buffer was full: the event is skipped, like MeteorCloud does for a slow reader.
    if (this.ended || (conn.aborted && this.buffer.length >= this.capacity && this.readers.length === 0)) return;
    const reader = this.readers.shift();
    if (reader) {
      this.rejecters.shift();
      reader({ value: ev, done: false });
      return;
    }
    this.buffer.push(ev);
  }

  /** @internal */
  fail(err: MeteorCloudError | undefined): void {
    if (this.ended) return;
    this.ended = true;
    this.endError = err;
    this.waiting?.(err);
    this.waiting = undefined;
    for (const w of this.spaceWaiters.splice(0)) w();
    const readers = this.readers.splice(0);
    const rejecters = this.rejecters.splice(0);
    readers.forEach((r, i) => (err ? rejecters[i]!(err) : r({ value: undefined, done: true })));
    for (const cb of this.doneCallbacks.splice(0)) cb();
  }

  /** Why the subscription ended: undefined while it runs or after close, a PermissionDeniedError or ValidationError when MeteorCloud refused it after a reconnect. */
  get error(): MeteorCloudError | undefined {
    return this.endError;
  }

  /** Whether the subscription ended. */
  get closed(): boolean {
    return this.ended;
  }

  /** Resolves when the subscription ends. */
  done(): Promise<void> {
    return this.ended ? Promise.resolve() : new Promise((r) => this.doneCallbacks.push(r));
  }

  /**
   * The next event. Events already buffered are returned even after the
   * subscription ended; then it rejects with `error`, or ClosedError.
   * With a signal, rejects with its reason when it aborts first.
   */
  async next(signal?: AbortSignal): Promise<Event> {
    const r = await this.read(signal);
    if (r.done) throw new ClosedError("The subscription is closed", { code: "closed" });
    return r.value;
  }

  private read(signal?: AbortSignal): Promise<IteratorResult<Event>> {
    const ev = this.buffer.shift();
    if (ev) {
      this.spaceWaiters.shift()?.();
      return Promise.resolve({ value: ev, done: false });
    }
    if (this.ended) {
      return this.endError ? Promise.reject(this.endError) : Promise.resolve({ value: undefined, done: true });
    }
    if (signal?.aborted) return Promise.reject(signal.reason);
    return new Promise((resolve, reject) => {
      const onAbort = () => {
        const i = this.readers.indexOf(res);
        if (i >= 0) {
          this.readers.splice(i, 1);
          this.rejecters.splice(i, 1);
        }
        reject(signal!.reason);
      };
      const res = (v: IteratorResult<Event>) => {
        signal?.removeEventListener("abort", onAbort);
        resolve(v);
      };
      const rej = (e: unknown) => {
        signal?.removeEventListener("abort", onAbort);
        reject(e);
      };
      this.readers.push(res);
      this.rejecters.push(rej);
      signal?.addEventListener("abort", onAbort, { once: true });
      // A delivery waiting for space can hand its event straight to this reader.
      this.spaceWaiters.shift()?.();
    });
  }

  /** Iterates events until the subscription ends; ends without an error after close. */
  [Symbol.asyncIterator](): AsyncIterator<Event> {
    return {
      next: () => this.read(),
      return: async () => {
        this.close();
        return { value: undefined, done: true };
      },
    };
  }

  /** Ends the subscription. */
  close(): void {
    this.live.remove(this.id);
    this.fail(undefined);
  }
}
