import type { WorkloadKind } from "@/api/fleet";

/** What the Settings step edits: the artifact's defaults as text, changed per Deploy. */
export type SettingsForm = {
  /** One `host:container` mapping per line (docker only). */
  ports: string;
  /** `KEY=value` per line (docker and compose). */
  env: string;
  /** `KEY=value` per line, stored encrypted (docker only). */
  secrets: string;
  /** Any other overrides as a JSON object (health_check, volumes, resources, command, ...). */
  extra: string;
};

/** Content fields come from the artifact; a Deploy cannot change them. */
const CONTENT_FIELDS = ["image", "image_digest", "registry", "registry_images", "secret_env"];

export function supportsPorts(kind: WorkloadKind): boolean {
  return kind === "docker";
}

export function supportsEnv(kind: WorkloadKind): boolean {
  return kind === "docker" || kind === "docker_compose";
}

export function supportsSecrets(kind: WorkloadKind): boolean {
  return kind === "docker" || kind === "docker_compose";
}

/** A stack's ${NAME}s that every deploy must give a value for. */
export function requiredSecrets(kind: WorkloadKind, spec: Record<string, unknown>): string[] {
  if (kind !== "docker_compose" || !Array.isArray(spec.secret_env)) return [];
  return spec.secret_env.filter((name): name is string => typeof name === "string");
}

function envText(env: unknown): string {
  if (!env || typeof env !== "object" || Array.isArray(env)) return "";
  return Object.entries(env as Record<string, unknown>)
    .map(([key, value]) => `${key}=${String(value)}`)
    .join("\n");
}

function portsText(ports: unknown): string {
  return Array.isArray(ports) ? ports.map(String).join("\n") : "";
}

/** The form for a Deploy of an artifact with these defaults, optionally with earlier overrides on top. */
export function settingsForm(
  defaults: Record<string, unknown>,
  overrides: Record<string, unknown> = {},
): SettingsForm {
  const merged = { ...defaults, ...overrides };
  const extra = Object.fromEntries(
    Object.entries(overrides).filter(([key]) => key !== "ports" && key !== "env"),
  );
  return {
    ports: portsText(merged.ports),
    env: envText(merged.env),
    secrets: "",
    extra: Object.keys(extra).length ? JSON.stringify(extra, null, 2) : "",
  };
}

/** `KEY=value` lines to an object; throws with the line that is wrong. */
export function parseKeyValues(text: string, what: string): Record<string, string> {
  const result: Record<string, string> = {};
  text.split("\n").forEach((raw, index) => {
    const line = raw.trim();
    if (!line || line.startsWith("#")) return;
    const at = line.indexOf("=");
    const key = at > 0 ? line.slice(0, at).trim() : "";
    if (!/^[A-Za-z_][A-Za-z0-9_]*$/.test(key)) {
      throw new Error(`${what}, line ${index + 1}: use NAME=value.`);
    }
    result[key] = line.slice(at + 1);
  });
  return result;
}

function parsePorts(text: string): string[] {
  return text
    .split(/[\n,]/)
    .map((item) => item.trim())
    .filter(Boolean);
}

function sameJson(a: unknown, b: unknown): boolean {
  return JSON.stringify(a ?? null) === JSON.stringify(b ?? null);
}

/**
 * The overrides and secrets a Deploy sends: only what differs from the artifact's defaults.
 * Throws an Error with a message for the user when the form is not valid.
 */
export function buildSettings(
  kind: WorkloadKind,
  defaults: Record<string, unknown>,
  form: SettingsForm,
  /** Secret names whose values are reused from an earlier deploy. */
  reused: string[] = [],
): { overrides: Record<string, unknown>; secrets: Record<string, string> } {
  let overrides: Record<string, unknown> = {};
  if (form.extra.trim()) {
    let parsed: unknown;
    try {
      parsed = JSON.parse(form.extra);
    } catch {
      throw new Error("Other settings must be a JSON object.");
    }
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      throw new Error("Other settings must be a JSON object.");
    }
    overrides = { ...(parsed as Record<string, unknown>) };
    const content = CONTENT_FIELDS.filter((key) => key in overrides);
    if (content.length) {
      throw new Error(
        `${content.join(", ")} come from the artifact. Deploy another version to change them.`,
      );
    }
  }
  if (supportsPorts(kind)) {
    const ports = parsePorts(form.ports);
    if (!sameJson(ports, Array.isArray(defaults.ports) ? defaults.ports.map(String) : [])) {
      overrides.ports = ports;
    }
  }
  if (supportsEnv(kind)) {
    const env = parseKeyValues(form.env, "Environment");
    const base = (defaults.env as Record<string, unknown> | undefined) ?? {};
    const baseText = Object.fromEntries(Object.entries(base).map(([k, v]) => [k, String(v)]));
    if (!sameJson(env, baseText)) overrides.env = env;
  }
  const secrets = supportsSecrets(kind) ? parseKeyValues(form.secrets, "Secrets") : {};
  const env = (overrides.env ?? defaults.env ?? {}) as Record<string, unknown>;
  const clash = Object.keys(secrets).filter((key) => key in env);
  if (clash.length) {
    throw new Error(`${clash.join(", ")} is set in environment and in secrets.`);
  }
  const missing = requiredSecrets(kind, defaults).filter(
    (name) => !(name in secrets) && !reused.includes(name),
  );
  if (missing.length) {
    throw new Error(`This stack needs a value for ${missing.join(", ")} under Secrets.`);
  }
  return { overrides, secrets };
}
