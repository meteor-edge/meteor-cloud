import { readFileSync } from "node:fs";
import http from "node:http";
import https from "node:https";
import type { Config } from "./config.js";
import { ConfigurationError, errorFromResponse, MeteorCloudError, UnavailableError, ValidationError } from "./errors.js";
import type { Logger } from "./log.js";
import type { TokenSource } from "./token.js";

/** Version of the SDK, sent in the User-Agent. */
export const VERSION = "0.1.0";
export const USER_AGENT = `meteorcloud-typescript/${VERSION}`;

// A token that was just issued or rotated may take a few seconds to reach the
// data plane, so a 401 shortly after a token was loaded is retried for a while
// instead of failing at once.
const FRESH_TOKEN_WINDOW_MS = 60_000;
const FRESH_TOKEN_GRACE_MS = 15_000;
const MAX_RETRY_AFTER_MS = 30_000;
const MAX_ANSWER_BYTES = 64 << 20;
const RETRY_STATUS = new Set([429, 502, 503, 504]);

export type Query = Record<string, string | undefined>;

interface Attempt {
  error?: MeteorCloudError;
  status: number; // 0 for a network error
  retryAfterMs: number;
  body?: unknown;
}

/** Exponential backoff with full jitter, in milliseconds. */
export function backoffMs(attempt: number): number {
  return Math.random() * Math.min(5000, 200 * 2 ** Math.min(attempt, 16));
}

/** Waits ms, or rejects with the signal's reason when it aborts. */
export function sleep(ms: number, signal?: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) return reject(signal.reason);
    const onAbort = () => {
      clearTimeout(timer);
      reject(signal!.reason);
    };
    const timer = setTimeout(() => {
      signal?.removeEventListener("abort", onAbort);
      resolve();
    }, ms);
    signal?.addEventListener("abort", onAbort, { once: true });
  });
}

/**
 * Sends requests with the token, retries what is safe to retry and maps error
 * answers to SDK errors.
 */
export class Transport {
  readonly agent: http.Agent;
  /** Waits between attempts; tests replace it. */
  sleep: (ms: number, signal?: AbortSignal) => Promise<void> = sleep;
  /** The clock for retry deadlines; tests replace it together with sleep. */
  now: () => number = Date.now;

  readonly config: Config;
  readonly tokens: TokenSource;
  readonly log: Logger;

  constructor(config: Config, tokens: TokenSource, log: Logger) {
    this.config = config;
    this.tokens = tokens;
    this.log = log;
    if (config.endpoint.startsWith("https://")) {
      let ca: Buffer | undefined;
      if (config.caFile) {
        try {
          ca = readFileSync(config.caFile);
        } catch (err) {
          throw new ConfigurationError(`Cannot read METEORCLOUD_CA_FILE: ${(err as Error).message}`, {
            code: "bad_ca_file",
            cause: err,
          });
        }
        if (!ca.toString("utf8").includes("-----BEGIN CERTIFICATE-----")) {
          throw new ConfigurationError("METEORCLOUD_CA_FILE holds no PEM certificate", { code: "bad_ca_file" });
        }
      }
      this.agent = new https.Agent({ keepAlive: true, ca, minVersion: "TLSv1.2" });
    } else {
      this.agent = new http.Agent({ keepAlive: true });
    }
  }

  /** TLS options for other connections to the same endpoint (the live connection). */
  get ca(): Buffer | undefined {
    return (this.agent as https.Agent).options?.ca as Buffer | undefined;
  }

  /**
   * Sends one call, retrying what is safe to retry. Every call the SDK makes is
   * idempotent (messages carry ids, commands an idempotency key), so network
   * errors, overload and rate limits are retried until the retry time runs out.
   * Returns the decoded JSON answer.
   */
  async request<T = unknown>(method: string, path: string, query?: Query, body?: unknown, signal?: AbortSignal): Promise<T> {
    let payload: string | undefined;
    if (body !== undefined) {
      try {
        payload = JSON.stringify(body);
      } catch (err) {
        throw new ValidationError(`Cannot encode the request: ${(err as Error).message}`, {
          code: "invalid_payload",
          cause: err,
        });
      }
    }
    let target = this.config.endpoint + path;
    const params = new URLSearchParams();
    for (const [k, v] of Object.entries(query ?? {})) if (v !== undefined) params.set(k, v);
    const qs = params.toString();
    if (qs) target += "?" + qs;

    const deadline = this.now() + this.config.retryTimeSeconds * 1000;
    let authDeadline = 0;
    for (let attempt = 0; ; attempt++) {
      let delay = backoffMs(attempt);
      const result = await this.once(method, target, payload, signal);
      if (!result.error) return result.body as T;
      const last = result.error;
      if (result.status === 401) {
        const changed = this.tokens.refresh();
        const now = this.now();
        if (authDeadline === 0) authDeadline = now + FRESH_TOKEN_GRACE_MS;
        if (!(changed || this.tokens.fresh(FRESH_TOKEN_WINDOW_MS)) || now >= authDeadline) throw last;
        delay = Math.max(delay, 1000);
      } else if (result.status !== 0 && !RETRY_STATUS.has(result.status)) {
        throw last;
      } else if (result.retryAfterMs > 0) {
        delay = Math.max(delay, Math.min(result.retryAfterMs, MAX_RETRY_AFTER_MS));
      }
      if (this.now() + delay >= deadline) throw last;
      this.log.warn("request failed, retrying", { path, attempt: attempt + 1, error: last.code });
      await this.sleep(delay, signal);
    }
  }

  private once(method: string, target: string, payload: string | undefined, signal?: AbortSignal): Promise<Attempt> {
    const token = this.tokens.get();
    if (signal?.aborted) return Promise.reject(signal.reason);
    const url = new URL(target);
    const lib = url.protocol === "https:" ? https : http;
    const headers: Record<string, string> = {
      Authorization: `Bearer ${token}`,
      "User-Agent": USER_AGENT,
      Accept: "application/json",
    };
    if (payload !== undefined) {
      headers["Content-Type"] = "application/json";
      headers["Content-Length"] = String(Buffer.byteLength(payload));
    }
    return new Promise<Attempt>((resolve, reject) => {
      let settled = false;
      const done = (fn: () => void) => {
        if (settled) return;
        settled = true;
        clearTimeout(timer);
        signal?.removeEventListener("abort", onAbort);
        fn();
      };
      const unreachable = (message: string, cause?: unknown) =>
        done(() =>
          resolve({ error: new UnavailableError(message, { code: "unreachable", cause }), status: 0, retryAfterMs: 0 }),
        );
      const req = lib.request(url, { method, headers, agent: this.agent }, (res) => {
        const chunks: Buffer[] = [];
        let size = 0;
        res.on("data", (c: Buffer) => {
          size += c.length;
          if (size > MAX_ANSWER_BYTES) {
            req.destroy(new Error("answer too large"));
            return;
          }
          chunks.push(c);
        });
        res.on("error", (err) => unreachable(`Answer cut off: ${err.message}`, err));
        res.on("close", () => {
          if (!res.complete) unreachable("Answer cut off");
        });
        res.on("end", () => {
          const status = res.statusCode ?? 0;
          const raw = Buffer.concat(chunks).toString("utf8");
          if (status >= 200 && status < 300) {
            if (raw.trim() === "") return done(() => resolve({ status, retryAfterMs: 0, body: undefined }));
            try {
              const body = JSON.parse(raw) as unknown;
              return done(() => resolve({ status, retryAfterMs: 0, body }));
            } catch (err) {
              return done(() =>
                resolve({
                  error: new UnavailableError(`MeteorCloud sent an answer the SDK cannot read: ${(err as Error).message}`, {
                    code: "bad_response",
                    status,
                  }),
                  status: -1, // not retried
                  retryAfterMs: 0,
                }),
              );
            }
          }
          let code = "";
          let message = "";
          try {
            const parsed = JSON.parse(raw) as { error?: { code?: unknown; message?: unknown } };
            code = typeof parsed.error?.code === "string" ? parsed.error.code : "";
            message = typeof parsed.error?.message === "string" ? parsed.error.message : "";
          } catch {
            // not JSON: keep the generic message
          }
          const header = res.headers["retry-after"];
          const secs = typeof header === "string" && /^\d+$/.test(header.trim()) ? Number(header.trim()) : 0;
          done(() => resolve({ error: errorFromResponse(status, code, message), status, retryAfterMs: secs * 1000 }));
        });
      });
      // The time limit for one attempt covers connecting, sending and the whole answer.
      const timer = setTimeout(() => {
        req.destroy(new Error(`no answer within ${this.config.timeoutSeconds} s`));
      }, this.config.timeoutSeconds * 1000);
      const onAbort = () => {
        req.destroy();
        done(() => reject(signal!.reason));
      };
      signal?.addEventListener("abort", onAbort, { once: true });
      req.on("error", (err) => unreachable(`Cannot reach MeteorCloud: ${err.message}`, err));
      req.end(payload);
    });
  }

  close(): void {
    this.agent.destroy();
  }
}
