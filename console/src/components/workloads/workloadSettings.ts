import type { WorkloadKind } from "@/api/fleet";
import { bindProblem, deviceProblem, lines } from "@/components/apps/hostAccess";

type AppResources = { memory_mb: number | null; cpu_millis: number | null };

/**
 * The settings of a workload as one form edits them, for Run an app and for the Deploy of an
 * artifact alike. Which of them a kind has comes from workloadOptions.
 */
export type PortRow = { host: string; container: string };
/** stored: a secret that already has a value, kept while the value is empty. */
export type EnvRow = { key: string; value: string; secret: boolean; stored?: boolean };

export type WorkloadSettings = {
  ports: PortRow[];
  env: EnvRow[];
  /** One named volume per line. */
  volumes: string;
  /** One host device per line. */
  devices: string;
  /** One path on the device per line. */
  binds: string;
  privileged: boolean;
  /** Megabytes, empty for no limit. */
  memory: string;
  /** CPUs (0.5 is half of one), empty for no limit. */
  cpus: string;
};

export type WorkloadOptions = {
  ports: boolean;
  env: boolean;
  secrets: boolean;
  volumes: boolean;
  /** Devices, host paths and privileged mode. */
  hostAccess: boolean;
  /** Memory and CPU limits. */
  limits: boolean;
};

/** What a kind's install spec can set: a single container all of it, a stack its ${NAME}s. */
export function workloadOptions(kind: WorkloadKind): WorkloadOptions {
  const docker = kind === "docker";
  const containers = docker || kind === "docker_compose";
  return {
    ports: docker,
    env: containers,
    secrets: containers,
    volumes: docker,
    hostAccess: docker,
    limits: docker,
  };
}

/** The spec fields the form edits for each option. */
export const OPTION_FIELDS: Record<keyof WorkloadOptions, string[]> = {
  ports: ["ports"],
  env: ["env"],
  secrets: [],
  volumes: ["volumes"],
  hostAccess: ["devices", "binds", "privileged"],
  limits: ["resources"],
};

export function editedFields(options: WorkloadOptions): string[] {
  return (Object.keys(OPTION_FIELDS) as (keyof WorkloadOptions)[])
    .filter((option) => options[option])
    .flatMap((option) => OPTION_FIELDS[option]);
}

const strings = (value: unknown): string[] =>
  Array.isArray(value) ? value.map(String).filter(Boolean) : [];

export function portText(port: PortRow): string {
  return port.host ? `${port.host}:${port.container}` : port.container;
}

/**
 * The form for a spec. Secret rows are its secret_env names and storedSecrets (names whose
 * value the server already has: they stay while their value is left empty).
 */
export function workloadSettingsFrom(
  spec: Record<string, unknown>,
  storedSecrets: string[] = [],
): WorkloadSettings {
  const env = spec.env && typeof spec.env === "object" && !Array.isArray(spec.env) ? spec.env : {};
  const secretNames = [...new Set([...strings(spec.secret_env), ...storedSecrets])];
  const resources = (spec.resources ?? {}) as Partial<AppResources>;
  return {
    ports: strings(spec.ports).map((port) => {
      const at = port.lastIndexOf(":");
      return { host: port.slice(0, Math.max(at, 0)), container: port.slice(at + 1) };
    }),
    env: [
      ...Object.entries(env as Record<string, unknown>).map(([key, value]) => ({
        key,
        value: String(value),
        secret: false,
      })),
      ...secretNames.map((key) => ({
        key,
        value: "",
        secret: true,
        stored: storedSecrets.includes(key),
      })),
    ],
    volumes: strings(spec.volumes).join("\n"),
    devices: strings(spec.devices).join("\n"),
    binds: strings(spec.binds).join("\n"),
    privileged: spec.privileged === true,
    memory: resources.memory_mb ? String(resources.memory_mb) : "",
    cpus: resources.cpu_millis ? String(resources.cpu_millis / 1000) : "",
  };
}

/** True when the settings use something under Advanced (device access or limits). */
export function usesAdvanced(settings: WorkloadSettings): boolean {
  return Boolean(
    lines(settings.devices).length ||
    lines(settings.binds).length ||
    settings.privileged ||
    settings.memory ||
    settings.cpus,
  );
}

export type WorkloadProblems = {
  ports: string | null;
  env: string | null;
  volumes: string | null;
  devices: string | null;
  binds: string | null;
  limits: string | null;
};

function isPort(value: string): boolean {
  return /^\d{1,5}$/.test(value) && Number(value) >= 1 && Number(value) <= 65535;
}

const VOLUME_RE = /^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}:\/[^:\s]+(:ro)?$/;
export const ENV_NAME_RE = /^[A-Za-z_][A-Za-z0-9_.-]*$/;

/**
 * What is wrong with the settings, per field (null when fine). knownPorts are ports of the
 * artifact or app as they are, in forms the rows do not edit (127.0.0.1:80:80, 53/udp).
 */
export function workloadProblems(
  settings: WorkloadSettings,
  options: WorkloadOptions,
  knownPorts: string[] = [],
): WorkloadProblems {
  const known = new Set(knownPorts);
  const names = settings.env.filter((row) => row.key).map((row) => row.key);
  const twice = names.find((name, index) => names.indexOf(name) !== index);
  const volumes = lines(settings.volumes);
  const ports =
    options.ports &&
    settings.ports.some(
      (port) => !known.has(portText(port)) && !(isPort(port.host) && isPort(port.container)),
    )
      ? "Ports are 1 to 65535."
      : null;
  const env = !options.env
    ? null
    : names.some((name) => !ENV_NAME_RE.test(name))
      ? 'Names are letters, digits, "_", "." and "-".'
      : twice
        ? `${twice} is set twice.`
        : null;
  const volumeProblem = !options.volumes
    ? null
    : volumes.some((line) => /^[^:]+:\/dev(\/|:|$)/.test(line))
      ? // A volume at /dev/video0 is an empty directory, not the camera.
        "A volume cannot be mounted under /dev. Put host devices such as /dev/video0 in Devices."
      : volumes.some((line) => !VOLUME_RE.test(line))
        ? "Use name:/path in the container, :ro for read-only."
        : null;
  const limits =
    options.limits &&
    ((settings.memory !== "" && !/^\d+$/.test(settings.memory)) ||
      (settings.cpus !== "" && !(Number(settings.cpus) >= 0.05)))
      ? "Memory is whole megabytes; CPU is at least 0.05."
      : null;
  return {
    ports,
    env,
    volumes: volumeProblem,
    devices: options.hostAccess
      ? (lines(settings.devices).map(deviceProblem).find(Boolean) ?? null)
      : null,
    binds: options.hostAccess
      ? (lines(settings.binds).map(bindProblem).find(Boolean) ?? null)
      : null,
    limits,
  };
}

export function firstProblem(problems: WorkloadProblems): string | null {
  return Object.values(problems).find(Boolean) ?? null;
}

/** The spec fields of the settings (a single container has all of them). */
export type WorkloadFields = {
  ports: string[];
  env: Record<string, string>;
  volumes: string[];
  devices: string[];
  binds: string[];
  privileged: boolean;
  resources: AppResources | null;
};

export function workloadFields(settings: WorkloadSettings): {
  fields: WorkloadFields;
  /** Secret values to store. */
  secrets: Record<string, string>;
  /** Secrets whose stored value stays. */
  kept: string[];
} {
  const rows = settings.env.filter((row) => row.key);
  const keep = (row: EnvRow) => row.stored === true && row.value === "";
  return {
    fields: {
      ports: settings.ports.map(portText),
      env: Object.fromEntries(rows.filter((row) => !row.secret).map((row) => [row.key, row.value])),
      volumes: lines(settings.volumes),
      devices: lines(settings.devices),
      binds: lines(settings.binds),
      privileged: settings.privileged,
      resources:
        settings.memory || settings.cpus
          ? {
              memory_mb: settings.memory ? Number(settings.memory) : null,
              cpu_millis: settings.cpus ? Math.round(Number(settings.cpus) * 1000) : null,
            }
          : null,
    },
    secrets: Object.fromEntries(
      rows.filter((row) => row.secret && !keep(row)).map((row) => [row.key, row.value]),
    ),
    kept: rows.filter((row) => row.secret && keep(row)).map((row) => row.key),
  };
}
