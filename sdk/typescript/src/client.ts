import { configFromEnv, resolveConfig, type Config, type ConfigOptions } from "./config.js";
import { Commands } from "./commands.js";
import { ClosedError } from "./errors.js";
import { Live, type LiveHost } from "./live.js";
import { stderrLogger, type Logger } from "./log.js";
import { identityFromWire, type Identity } from "./models.js";
import { Streams, type CallOptions, type StreamsHost } from "./streams.js";
import { TokenSource } from "./token.js";
import { Transport } from "./transport.js";

export interface ClientOptions {
  /** Where retries, reconnects and handler failures are reported (default: warnings to stderr). */
  logger?: Logger;
}

/**
 * A MeteorCloud client. Create one per process and reuse it.
 *
 * ```ts
 * const client = MeteorCloud.fromEnv();
 * await client.telemetry.publish("energy.meter", { power_w: 230 });
 * await client.close();
 * ```
 */
/** How long close lets running command handlers finish. */
export const DRAIN_TIMEOUT_MS = 10_000;

export interface RunOptions {
  /** Stops run when it aborts. */
  signal?: AbortSignal;
  /** Also stop on SIGINT and SIGTERM (default true). */
  handleSignals?: boolean;
}

export class MeteorCloud implements StreamsHost, LiveHost {
  readonly config: Config;
  readonly telemetry: Streams;
  readonly events: Streams;
  readonly inference: Streams;
  /** Send commands, and handle commands sent to this application. */
  readonly commands: Commands;
  /** @internal */
  readonly live: Live;
  /** @internal */
  readonly http: Transport;
  /** @internal */
  readonly log: Logger;
  /** @internal */
  readonly tokens: TokenSource;
  protected closing = false;
  protected closed = false;
  private closingDone: Promise<void> = Promise.resolve();

  /** Builds a client from METEORCLOUD_* variables; `overrides` win over them. */
  static fromEnv(overrides: ConfigOptions = {}, options: ClientOptions = {}): MeteorCloud {
    return new MeteorCloud(configFromEnv(process.env, overrides), options);
  }

  constructor(config: ConfigOptions | Config, options: ClientOptions = {}) {
    this.config = resolveConfig(config);
    this.log = options.logger ?? stderrLogger;
    this.tokens = new TokenSource(this.config.token, this.config.tokenFile);
    this.http = new Transport(this.config, this.tokens, this.log);
    this.telemetry = new Streams(this, "telemetry");
    this.events = new Streams(this, "event");
    this.inference = new Streams(this, "inference");
    this.commands = new Commands(this);
    this.live = new Live(this);
  }

  /** @internal */
  onCommand(raw: Record<string, unknown>): void {
    this.commands.onCommand(raw);
  }

  /** Whether the live connection (subscriptions and commands) is up. */
  get connected(): boolean {
    return this.live.isConnected;
  }

  /**
   * Opens the live connection and starts handling commands registered with
   * commands.handle, without blocking. subscribe starts the connection by itself.
   */
  start(): void {
    this.checkOpen();
    this.live.start();
  }

  /**
   * Starts like start, waits until `signal` aborts (or SIGINT / SIGTERM), then
   * closes the client.
   */
  async run(options: RunOptions = {}): Promise<void> {
    this.start();
    await new Promise<void>((resolve) => {
      const stop = () => {
        options.signal?.removeEventListener("abort", stop);
        if (options.handleSignals !== false) {
          process.off("SIGINT", stop);
          process.off("SIGTERM", stop);
        }
        resolve();
      };
      if (options.signal?.aborted) return stop();
      options.signal?.addEventListener("abort", stop, { once: true });
      if (options.handleSignals !== false) {
        process.once("SIGINT", stop);
        process.once("SIGTERM", stop);
      }
    });
    await this.close();
  }

  /** @internal Throws ClosedError after close. */
  checkOpen(): void {
    if (this.closed) throw new ClosedError("The client is closed", { code: "closed" });
  }

  /** Who the token acts as, with its permissions. */
  async whoami(options: CallOptions = {}): Promise<Identity> {
    this.checkOpen();
    const raw = await this.http.request<Record<string, unknown>>("GET", "/v1/whoami", undefined, undefined, options.signal);
    return identityFromWire(raw ?? {});
  }

  /**
   * Shuts down: running command handlers get 10 s to finish (and may still use
   * the client meanwhile), then subscriptions and connections close. Calls after
   * close throw ClosedError. Do not await close inside a command handler: it
   * would wait for that handler.
   */
  async close(): Promise<void> {
    if (this.closing) return this.closingDone;
    this.closing = true;
    this.closingDone = (async () => {
      await this.commands.drain(DRAIN_TIMEOUT_MS);
      this.closed = true;
      await this.live.close();
      this.http.close();
    })();
    return this.closingDone;
  }

  async [Symbol.asyncDispose](): Promise<void> {
    await this.close();
  }
}
