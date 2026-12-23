import type { WorkloadKind } from "@/api/fleet";
import {
  editedFields,
  firstProblem,
  workloadFields,
  workloadOptions,
  workloadProblems,
  workloadSettingsFrom,
  type WorkloadFields,
  type WorkloadSettings,
} from "@/components/workloads/workloadSettings";

/** What the Settings step edits: the artifact's defaults, changed per Deploy. */
export type SettingsForm = {
  /** The settings the kind has, in the same form as Run an app. */
  workload: WorkloadSettings;
  /** Application slug this workload is bound to. Empty: the app does not use the SDK. */
  application: string;
  /** Environment label on the minted token. */
  environment: string;
  /** Overrides the Settings form does not edit (health_check, command, restart, ...). */
  extra: string;
};

/** Docker and Compose can bind to an application; systemd cannot. */
export function supportsApplicationBinding(kind: WorkloadKind): boolean {
  return kind === "docker" || kind === "docker_compose";
}

function bindingOf(spec: Record<string, unknown>): { application: string; environment: string } {
  const raw = spec.meteorcloud;
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) {
    return { application: "", environment: "production" };
  }
  const binding = raw as { application?: unknown; environment?: unknown };
  const application = typeof binding.application === "string" ? binding.application : "";
  const environment =
    typeof binding.environment === "string" && binding.environment
      ? binding.environment
      : "production";
  return { application, environment };
}

function bindingFields(kind: WorkloadKind): string[] {
  return supportsApplicationBinding(kind) ? ["meteorcloud"] : [];
}

/** Content fields come from the artifact; a Deploy cannot change them. */
const CONTENT_FIELDS = ["image", "image_digest", "registry", "registry_images", "secret_env"];

export function supportsSecrets(kind: WorkloadKind): boolean {
  return workloadOptions(kind).secrets;
}

/** A stack's ${NAME}s that every deploy must give a value for. */
export function requiredSecrets(kind: WorkloadKind, spec: Record<string, unknown>): string[] {
  if (kind !== "docker_compose" || !Array.isArray(spec.secret_env)) return [];
  return spec.secret_env.filter((name): name is string => typeof name === "string");
}

/**
 * The form for a Deploy of an artifact with these defaults, optionally with earlier overrides on
 * top. reusedSecrets are the secret names an earlier Deploy has values for (kept unless replaced).
 */
export function settingsForm(
  kind: WorkloadKind,
  defaults: Record<string, unknown>,
  overrides: Record<string, unknown> = {},
  reusedSecrets: string[] = [],
): SettingsForm {
  const edited = [...editedFields(workloadOptions(kind)), ...bindingFields(kind)];
  const extra = Object.fromEntries(
    Object.entries(overrides).filter(([key]) => !edited.includes(key)),
  );
  const merged = { ...defaults, ...overrides };
  const binding = bindingOf(merged);
  return {
    workload: workloadSettingsFrom(merged, supportsSecrets(kind) ? reusedSecrets : []),
    application: supportsApplicationBinding(kind) ? binding.application : "",
    environment: binding.environment,
    extra: Object.keys(extra).length ? JSON.stringify(extra, null, 2) : "",
  };
}

/** A spec's value of a field the form edits, in the form workloadFields gives it. */
function defaultOf(key: keyof WorkloadFields, defaults: Record<string, unknown>): unknown {
  const value = defaults[key];
  switch (key) {
    case "env":
      return Object.fromEntries(
        Object.entries((value as Record<string, unknown> | undefined) ?? {}).map(([k, v]) => [
          k,
          String(v),
        ]),
      );
    case "privileged":
      return value === true;
    case "resources": {
      const limits = (value ?? {}) as { memory_mb?: number | null; cpu_millis?: number | null };
      return limits.memory_mb || limits.cpu_millis
        ? { memory_mb: limits.memory_mb || null, cpu_millis: limits.cpu_millis || null }
        : null;
    }
    default:
      return Array.isArray(value) ? value.map(String) : [];
  }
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
): { overrides: Record<string, unknown>; secrets: Record<string, string> } {
  const options = workloadOptions(kind);
  const fieldKeys = editedFields(options);
  const edited = [...fieldKeys, ...bindingFields(kind)];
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
    const twice = edited.filter((key) => key in overrides);
    if (twice.length) {
      throw new Error(`Set ${twice.join(", ")} in the fields above, not in Other settings.`);
    }
  }
  const knownPorts = Array.isArray(defaults.ports) ? defaults.ports.map(String) : [];
  const problem = firstProblem(workloadProblems(form.workload, options, knownPorts));
  if (problem) throw new Error(problem);

  const { fields, secrets: given, kept } = workloadFields(form.workload);
  // A secret row left empty sets nothing (an artifact's secret names are listed to be filled).
  const secrets = Object.fromEntries(Object.entries(given).filter(([, value]) => value !== ""));
  for (const key of fieldKeys as (keyof WorkloadFields)[]) {
    if (!sameJson(fields[key], defaultOf(key, defaults))) overrides[key] = fields[key];
  }
  if (supportsApplicationBinding(kind)) {
    const next = form.application.trim()
      ? {
          application: form.application.trim(),
          environment: form.environment.trim() || "production",
        }
      : null;
    const previous = bindingOf(defaults);
    const previousBinding = previous.application
      ? { application: previous.application, environment: previous.environment }
      : null;
    if (!sameJson(next, previousBinding)) overrides.meteorcloud = next;
  }
  if (!options.secrets) return { overrides, secrets: {} };
  const missing = requiredSecrets(kind, defaults).filter(
    (name) => !(name in secrets) && !kept.includes(name),
  );
  if (missing.length) {
    throw new Error(`This stack needs a secret value for ${missing.join(", ")}.`);
  }
  return { overrides, secrets };
}
