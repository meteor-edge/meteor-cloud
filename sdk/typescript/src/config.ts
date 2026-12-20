import { isIP } from "node:net";
import { ConfigurationError } from "./errors.js";

/** Where MeteorCloud mounts the application token on a device. */
export const DEFAULT_TOKEN_FILE = "/run/secrets/meteorcloud-token";

/**
 * How a client reaches MeteorCloud. Most applications use {@link configFromEnv}:
 * MeteorCloud sets the variables for applications it deploys to a device, and a
 * cloud application sets the same ones itself.
 *
 * | Variable | Option |
 * | --- | --- |
 * | `METEORCLOUD_ENDPOINT` | `endpoint`: base URL of the data API |
 * | `METEORCLOUD_TOKEN_FILE` | `tokenFile` (default `/run/secrets/meteorcloud-token`) |
 * | `METEORCLOUD_TOKEN` | `token`; prefer the file |
 * | `METEORCLOUD_APP_ID`, `METEORCLOUD_DEVICE_ID`, `METEORCLOUD_ENVIRONMENT` | informational |
 * | `METEORCLOUD_CA_FILE` | `caFile`: CA bundle for a private certificate authority |
 * | `METEORCLOUD_TIMEOUT` | `timeoutSeconds` for one HTTP request (default 10) |
 * | `METEORCLOUD_RETRY_TIME` | `retryTimeSeconds` to keep retrying a failed call (default 30, 0 = no retries) |
 * | `METEORCLOUD_ALLOW_INSECURE` | `allowInsecure`: allow http:// to a public address |
 *
 * The identity a call acts as always comes from the token.
 */
export interface ConfigOptions {
  endpoint?: string;
  token?: string;
  tokenFile?: string;
  appId?: string;
  deviceId?: string;
  environment?: string;
  caFile?: string;
  timeoutSeconds?: number;
  retryTimeSeconds?: number;
  /** Longest pause between reconnects of the live connection (default 30). */
  reconnectMaxDelaySeconds?: number;
  /** Events a subscription holds before the SDK stops reading (default 1000). */
  subscriptionBuffer?: number;
  /** Allow http:// to a public address. The token would travel unencrypted. */
  allowInsecure?: boolean;
}

/** A checked configuration with every default filled in. */
export interface Config {
  readonly endpoint: string;
  readonly token: string;
  readonly tokenFile: string;
  readonly appId: string;
  readonly deviceId: string;
  readonly environment: string;
  readonly caFile: string;
  readonly timeoutSeconds: number;
  readonly retryTimeSeconds: number;
  readonly reconnectMaxDelaySeconds: number;
  readonly subscriptionBuffer: number;
  readonly allowInsecure: boolean;
}

function truthy(v: string | undefined): boolean {
  return ["1", "true", "yes"].includes((v ?? "").trim().toLowerCase());
}

function seconds(env: Record<string, string | undefined>, name: string): number | undefined {
  const raw = (env[name] ?? "").trim();
  if (raw === "") return undefined;
  const n = Number(raw);
  if (!Number.isFinite(n) || n < 0) {
    throw new ConfigurationError(`${name} must be a number of seconds`, { code: "bad_setting" });
  }
  return n;
}

/** Reads the METEORCLOUD_* variables (from `process.env` unless `env` is given). Options in `overrides` win. */
export function configFromEnv(env: Record<string, string | undefined> = process.env, overrides: ConfigOptions = {}): Config {
  const get = (name: string): string | undefined => {
    const v = (env[name] ?? "").trim();
    return v === "" ? undefined : v;
  };
  const fromEnv: ConfigOptions = {
    endpoint: get("METEORCLOUD_ENDPOINT"),
    token: get("METEORCLOUD_TOKEN"),
    tokenFile: get("METEORCLOUD_TOKEN_FILE"),
    appId: get("METEORCLOUD_APP_ID"),
    deviceId: get("METEORCLOUD_DEVICE_ID"),
    environment: get("METEORCLOUD_ENVIRONMENT"),
    caFile: get("METEORCLOUD_CA_FILE"),
    timeoutSeconds: seconds(env, "METEORCLOUD_TIMEOUT"),
    retryTimeSeconds: seconds(env, "METEORCLOUD_RETRY_TIME"),
    allowInsecure: truthy(env["METEORCLOUD_ALLOW_INSECURE"]),
  };
  const merged: ConfigOptions = { ...fromEnv };
  for (const [k, v] of Object.entries(overrides)) {
    if (v !== undefined) (merged as Record<string, unknown>)[k] = v;
  }
  if (!merged.token && !merged.tokenFile) merged.tokenFile = DEFAULT_TOKEN_FILE;
  return resolveConfig(merged);
}

function positive(name: string, v: number | undefined, def: number, allowZero: boolean): number {
  if (v === undefined) return def;
  if (!Number.isFinite(v) || v < 0 || (!allowZero && v === 0)) {
    throw new ConfigurationError(`${name} must be a ${allowZero ? "non-negative" : "positive"} number`, { code: "bad_setting" });
  }
  return v;
}

/** Checks options and fills in defaults. Throws {@link ConfigurationError}. */
export function resolveConfig(o: ConfigOptions): Config {
  let endpoint = (o.endpoint ?? "").trim();
  while (endpoint.endsWith("/")) endpoint = endpoint.slice(0, -1);
  if (endpoint === "") {
    throw new ConfigurationError("No endpoint. Set METEORCLOUD_ENDPOINT, for example https://data.example.com", {
      code: "no_endpoint",
    });
  }
  if (!endpoint.startsWith("https://") && !endpoint.startsWith("http://")) {
    throw new ConfigurationError("METEORCLOUD_ENDPOINT must start with https:// or http://", { code: "bad_endpoint" });
  }
  let url: URL;
  try {
    url = new URL(endpoint);
  } catch {
    throw new ConfigurationError(`METEORCLOUD_ENDPOINT "${endpoint}" is not a URL`, { code: "bad_endpoint" });
  }
  if (url.hostname === "") {
    throw new ConfigurationError(`METEORCLOUD_ENDPOINT "${endpoint}" is not a URL`, { code: "bad_endpoint" });
  }
  const allowInsecure = o.allowInsecure ?? false;
  if (url.protocol === "http:" && !allowInsecure && !localHost(url.hostname)) {
    throw new ConfigurationError(
      "METEORCLOUD_ENDPOINT uses http:// to a public address, which would send the token unencrypted. " +
        "Use https://, or set METEORCLOUD_ALLOW_INSECURE=true if you accept that.",
      { code: "insecure_endpoint" },
    );
  }
  const token = (o.token ?? "").trim();
  const tokenFile = (o.tokenFile ?? "").trim();
  if (token === "" && tokenFile === "") {
    throw new ConfigurationError("No credentials. Set METEORCLOUD_TOKEN_FILE (or METEORCLOUD_TOKEN).", {
      code: "no_credentials",
    });
  }
  const buffer = o.subscriptionBuffer ?? 1000;
  return Object.freeze({
    endpoint,
    token,
    tokenFile: token === "" ? tokenFile : "",
    appId: o.appId ?? "",
    deviceId: o.deviceId ?? "",
    environment: o.environment ?? "",
    caFile: o.caFile ?? "",
    timeoutSeconds: positive("timeoutSeconds", o.timeoutSeconds || undefined, 10, false),
    retryTimeSeconds: positive("retryTimeSeconds", o.retryTimeSeconds, 30, true),
    reconnectMaxDelaySeconds: positive("reconnectMaxDelaySeconds", o.reconnectMaxDelaySeconds || undefined, 30, false),
    subscriptionBuffer: Number.isInteger(buffer) && buffer > 0 ? buffer : 1000,
    allowInsecure,
  });
}

/**
 * Whether plain http is acceptable: this machine, a private network address, or
 * a single-label name such as a container or LAN host name.
 */
export function localHost(hostname: string): boolean {
  let host = hostname.toLowerCase();
  if (host.startsWith("[") && host.endsWith("]")) host = host.slice(1, -1);
  if (host === "localhost" || host.endsWith(".localhost")) return true;
  const family = isIP(host);
  if (family === 0) return host !== "" && !host.includes(".");
  if (family === 4) return privateV4(host);
  if (host === "::1") return true;
  const mapped = /^::ffff:(\d+\.\d+\.\d+\.\d+)$/.exec(host);
  if (mapped?.[1]) return privateV4(mapped[1]);
  const first = parseInt(host.split(":")[0] || "0", 16);
  return (first & 0xfe00) === 0xfc00 || (first & 0xffc0) === 0xfe80; // fc00::/7, fe80::/10
}

function privateV4(ip: string): boolean {
  const [a = 0, b = 0] = ip.split(".").map(Number);
  return a === 127 || a === 10 || (a === 172 && b >= 16 && b <= 31) || (a === 192 && b === 168) || (a === 169 && b === 254);
}
