import { configFromEnv, resolveConfig, type Config, type ConfigOptions } from "./config.js";
import { ClosedError } from "./errors.js";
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
export class MeteorCloud implements StreamsHost {
  readonly config: Config;
  readonly telemetry: Streams;
  readonly events: Streams;
  readonly inference: Streams;
  /** @internal */
  readonly http: Transport;
  /** @internal */
  readonly log: Logger;
  /** @internal */
  readonly tokens: TokenSource;
  protected closing = false;
  protected closed = false;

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

  /** Closes connections. Calls after close throw ClosedError. */
  async close(): Promise<void> {
    if (this.closing) return;
    this.closing = true;
    this.closed = true;
    this.http.close();
  }

  async [Symbol.asyncDispose](): Promise<void> {
    await this.close();
  }
}
