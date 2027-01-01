/**
 * Stack builder: services as the form edits them, and the Compose YAML they stand for.
 *
 * `stackToCompose` writes the Compose file the YAML tab shows (the server writes the same file
 * on save, with images pinned to digests). `composeToStack` reads a pasted or edited Compose file
 * back into services, listing what it had to leave out (`build:`, `env_file:`, …) as warnings.
 */
import type { AppPage, AppSetting } from "@/api/fleet";
import { parseYamlObject, toYaml } from "@/lib/yaml";

export type DependsOnCondition =
  "service_started" | "service_healthy" | "service_completed_successfully";
export type RestartPolicy = "no" | "always" | "on-failure" | "unless-stopped";

export type StackHealthcheck = {
  test: string[];
  interval_seconds?: number;
  timeout_seconds?: number;
  retries?: number;
  start_period_seconds?: number;
};

export type StackService = {
  name: string;
  image: string;
  image_digest?: string;
  /** Replaces the image's entrypoint (["sh"] for an image whose entrypoint is its program). */
  entrypoint?: string[];
  command?: string[];
  environment?: Record<string, string>;
  ports?: string[];
  expose?: string[];
  volumes?: string[];
  depends_on?: Record<string, DependsOnCondition>;
  restart?: RestartPolicy;
  healthcheck?: StackHealthcheck;
  resources?: { memory_mb?: number; cpu_millis?: number };
  networks?: string[];
  devices?: string[];
  binds?: string[];
  /** Files or folders of the stack mounted into the service: "./nginx.conf:/etc/nginx/nginx.conf:ro". */
  files?: string[];
  network_mode?: "host";
  privileged?: boolean;
  /** Size of /dev/shm in MB (Docker's default is 64). */
  shm_size_mb?: number;
};

/** The x-meteorcloud part of a Compose file: labelled settings and the web page. */
export type StackPage = Pick<AppPage, "settings" | "web">;

export type StackParseResult = {
  services: StackService[];
  /** Only when the file has x-meteorcloud. */
  page?: StackPage;
  /** What the file had that a stack cannot hold (build:, env_file:, …), left out. */
  warnings: string[];
};

const CONDITIONS: DependsOnCondition[] = [
  "service_started",
  "service_healthy",
  "service_completed_successfully",
];
const RESTARTS: RestartPolicy[] = ["no", "always", "on-failure", "unless-stopped"];
const SERVICE_KEYS = new Set([
  "image",
  "entrypoint",
  "command",
  "environment",
  "ports",
  "expose",
  "volumes",
  "depends_on",
  "restart",
  "healthcheck",
  "deploy",
  "networks",
  "devices",
  "network_mode",
  "privileged",
  "shm_size",
]);
const TOP_LEVEL_KEYS = new Set(["services", "volumes", "networks", "name", "version"]);

function isObject(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function text(value: unknown): string {
  return value === null || value === undefined ? "" : String(value);
}

// ------------------------------------------------------------------ writing

function seconds(value: number | undefined): string | undefined {
  return value === undefined ? undefined : `${value}s`;
}

function prune<T extends Record<string, unknown>>(value: T): T {
  const out: Record<string, unknown> = {};
  for (const [key, item] of Object.entries(value)) {
    if (item === undefined || item === false) continue;
    // An empty entrypoint or command turns the image's own off.
    if (Array.isArray(item) && item.length === 0 && key !== "entrypoint" && key !== "command")
      continue;
    if (isObject(item) && Object.keys(item).length === 0) continue;
    out[key] = item;
  }
  return out as T;
}

/** The Compose document of the services, in the order and shape the server writes. */
export function composeDocument(services: StackService[]): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  const volumes = new Set<string>();
  const networks = new Set<string>();
  for (const service of services) {
    const check = service.healthcheck;
    const limits = prune({
      cpus: service.resources?.cpu_millis ? String(service.resources.cpu_millis / 1000) : undefined,
      memory: service.resources?.memory_mb ? `${service.resources.memory_mb}M` : undefined,
    });
    for (const entry of service.volumes ?? []) volumes.add(entry.split(":")[0]);
    for (const name of service.networks ?? []) networks.add(name);
    out[service.name || "service"] = prune({
      image: service.image,
      entrypoint: service.entrypoint,
      command: service.command,
      environment:
        service.environment && Object.keys(service.environment).length
          ? Object.fromEntries(
              Object.entries(service.environment).sort(([a], [b]) => (a < b ? -1 : 1)),
            )
          : undefined,
      ports: service.ports,
      expose: service.expose,
      volumes: [...(service.volumes ?? []), ...(service.files ?? []), ...(service.binds ?? [])],
      devices: service.devices,
      network_mode: service.network_mode,
      privileged: service.privileged ? true : undefined,
      shm_size: service.shm_size_mb ? `${service.shm_size_mb}m` : undefined,
      depends_on: service.depends_on
        ? Object.fromEntries(
            Object.entries(service.depends_on)
              .sort(([a], [b]) => (a < b ? -1 : 1))
              .map(([name, condition]) => [name, { condition }]),
          )
        : undefined,
      restart: service.restart ?? "unless-stopped",
      healthcheck: check
        ? prune({
            test: check.test,
            interval: seconds(check.interval_seconds),
            timeout: seconds(check.timeout_seconds),
            retries: check.retries,
            start_period: seconds(check.start_period_seconds),
          })
        : undefined,
      deploy: Object.keys(limits).length ? { resources: { limits } } : undefined,
      networks: service.networks,
    });
  }
  return prune({
    services: out,
    volumes: volumes.size
      ? Object.fromEntries([...volumes].sort().map((name) => [name, {}]))
      : undefined,
    networks: networks.size
      ? Object.fromEntries([...networks].sort().map((name) => [name, {}]))
      : undefined,
  });
}

export function stackToCompose(services: StackService[], page?: StackPage | null): string {
  if (!services.length) return "services: {}\n";
  const document = composeDocument(services);
  return toYaml(page ? { ...document, "x-meteorcloud": pageDocument(page) } : document);
}

function pageDocument(page: StackPage): Record<string, unknown> {
  return prune({
    web: page.web ? prune({ service: page.web.service ?? undefined, port: page.web.port }) : {},
    settings: Object.fromEntries(
      page.settings.map((setting) => [
        setting.name,
        prune({
          label: setting.label,
          type: setting.type === "text" ? undefined : setting.type,
          help: setting.help || undefined,
          required: setting.required || undefined,
          default: setting.default ?? undefined,
          options: setting.options.length
            ? Object.fromEntries(setting.options.map((item) => [item.value, item.label]))
            : undefined,
        }),
      ]),
    ),
  });
}

// ------------------------------------------------------------------ reading

/** "10s", "1m30s", "500ms", "2h" → whole seconds (at least 1 when not zero). */
export function parseDuration(value: unknown): number | undefined {
  if (typeof value === "number") return Math.round(value);
  const match = /^((\d+)h)?((\d+)m(?!s))?((\d+)s)?((\d+)ms)?$/.exec(text(value).trim());
  if (!match || !text(value).trim()) return undefined;
  const total =
    Number(match[2] ?? 0) * 3600 +
    Number(match[4] ?? 0) * 60 +
    Number(match[6] ?? 0) +
    Number(match[8] ?? 0) / 1000;
  return total > 0 ? Math.max(1, Math.round(total)) : 0;
}

/** "256M", "1g", "512mb", 268435456 → megabytes. */
export function parseMemory(value: unknown): number | undefined {
  if (typeof value === "number") return Math.round(value / (1024 * 1024));
  const match = /^(\d+(?:\.\d+)?)\s*([kmg]?)b?$/i.exec(text(value).trim());
  if (!match) return undefined;
  const amount = Number(match[1]);
  const unit = match[2].toLowerCase();
  const mb =
    unit === "g"
      ? amount * 1024
      : unit === "k"
        ? amount / 1024
        : unit === "m"
          ? amount
          : amount / (1024 * 1024);
  return Math.max(1, Math.round(mb));
}

/** A shell-like command line split into words, with "…" and '…' quoting. */
/** A command word that splitCommand reads back unchanged (quotes, spaces and empty words too). */
export function quoteCommandWord(word: string): string {
  if (word !== "" && !/[\s"']/.test(word)) return word;
  if (!word.includes('"')) return `"${word}"`;
  if (!word.includes("'")) return `'${word}'`;
  // Both quote kinds: single-quoted parts, each ' between them in double quotes.
  return word
    .split("'")
    .map((part) => `'${part}'`)
    .join(`"'"`);
}

export function splitCommand(line: string): string[] {
  const words: string[] = [];
  let current = "";
  let quote: string | null = null;
  let started = false;
  for (const char of line) {
    if (quote) {
      if (char === quote) quote = null;
      else current += char;
    } else if (char === '"' || char === "'") {
      quote = char;
      started = true;
    } else if (/\s/.test(char)) {
      if (started || current) words.push(current);
      current = "";
      started = false;
    } else {
      current += char;
    }
  }
  if (started || current) words.push(current);
  return words;
}

function stringList(value: unknown): string[] {
  if (Array.isArray(value)) return value.map(text).filter(Boolean);
  if (value === null || value === undefined) return [];
  return [text(value)];
}

function readEnvironment(value: unknown): Record<string, string> {
  const env: Record<string, string> = {};
  if (Array.isArray(value)) {
    for (const entry of value) {
      const [name, ...rest] = text(entry).split("=");
      if (name) env[name] = rest.join("=");
    }
  } else if (isObject(value)) {
    for (const [name, item] of Object.entries(value)) env[name] = text(item);
  }
  return env;
}

function readPort(value: unknown): string | null {
  if (!isObject(value)) return text(value) || null;
  const target = text(value.target);
  if (!target) return null;
  const published = text(value.published);
  const host = text(value.host_ip);
  const protocol = text(value.protocol);
  const mapping = published ? `${host ? `${host}:` : ""}${published}:${target}` : target;
  return protocol && protocol !== "tcp" ? `${mapping}/${protocol}` : mapping;
}

function readVolume(
  value: unknown,
  service: string,
  warnings: string[],
): { kind: "volume" | "bind" | "file"; entry: string } | null {
  let source: string;
  let target: string;
  let readOnly: boolean;
  if (isObject(value)) {
    source = text(value.source);
    target = text(value.target);
    readOnly = value.read_only === true;
    if (value.type && value.type !== "volume" && value.type !== "bind") {
      warnings.push(
        `${service}: volumes of type ${text(value.type)} are not supported and were left out.`,
      );
      return null;
    }
  } else {
    const parts = text(value).split(":");
    if (parts.length === 1) {
      warnings.push(
        `${service}: anonymous volume ${parts[0]} was left out; give it a name such as data:${parts[0]}.`,
      );
      return null;
    }
    [source, target] = parts;
    readOnly = parts[2] === "ro";
  }
  if (!source || !target) return null;
  const suffix = readOnly ? ":ro" : "";
  if (source.startsWith("/")) return { kind: "bind", entry: `${source}:${target}${suffix}` };
  if (source.startsWith("./") && source.length > 2 && !source.split("/").includes("..")) {
    // A file or folder next to the Compose file: shipped with the stack (Files tab).
    const path = source
      .slice(2)
      .split("/")
      .filter((part) => part && part !== ".")
      .join("/");
    // The stack's files are replaced with each version: always mounted read-only.
    if (path) {
      if (!readOnly)
        warnings.push(
          `${service}: ./${path} is mounted read-only on devices; keep data a service writes in a named volume.`,
        );
      return { kind: "file", entry: `./${path}:${target}:ro` };
    }
  }
  if (source.startsWith(".") || source.startsWith("~")) {
    warnings.push(
      `${service}: ${source} is outside the stack's folder. Mount files with ./path (Files tab), a named volume or an absolute path on the device.`,
    );
    return null;
  }
  return { kind: "volume", entry: `${source}:${target}${suffix}` };
}

function readHealthcheck(value: unknown): StackHealthcheck | undefined {
  if (!isObject(value)) return undefined;
  if (value.disable === true) return { test: ["NONE"] };
  let test: string[];
  if (Array.isArray(value.test)) test = value.test.map(text);
  else if (value.test) test = ["CMD-SHELL", text(value.test)];
  else return undefined;
  return prune({
    test,
    interval_seconds: parseDuration(value.interval),
    timeout_seconds: parseDuration(value.timeout),
    retries: typeof value.retries === "number" ? value.retries : undefined,
    start_period_seconds: parseDuration(value.start_period),
  });
}

function readService(name: string, raw: unknown, warnings: string[]): StackService {
  const service: StackService = { name, image: "" };
  if (!isObject(raw)) {
    warnings.push(`${name}: not a mapping, left empty.`);
    return service;
  }
  for (const key of Object.keys(raw)) {
    if (SERVICE_KEYS.has(key)) continue;
    if (key === "build") {
      warnings.push(
        `${name}: build is not supported: devices only pull images. Push the image to the registry (meteorcli stack push builds it for you) and set image.`,
      );
    } else if (key === "container_name") {
      warnings.push(`${name}: container_name was left out: containers are named after the stack.`);
    } else {
      warnings.push(`${name}: ${key} is not supported and was left out.`);
    }
  }
  service.image = text(raw.image);
  if (raw.entrypoint !== undefined && raw.entrypoint !== null) {
    service.entrypoint = Array.isArray(raw.entrypoint)
      ? raw.entrypoint.map(text)
      : splitCommand(text(raw.entrypoint));
  }
  if (raw.command !== undefined && raw.command !== null) {
    service.command = Array.isArray(raw.command)
      ? raw.command.map(text)
      : splitCommand(text(raw.command));
  }
  const environment = readEnvironment(raw.environment);
  if (Object.keys(environment).length) service.environment = environment;
  const ports = (Array.isArray(raw.ports) ? raw.ports : [])
    .map(readPort)
    .filter((p): p is string => Boolean(p));
  if (ports.length) service.ports = ports;
  const expose = stringList(raw.expose);
  if (expose.length) service.expose = expose;
  for (const entry of Array.isArray(raw.volumes) ? raw.volumes : []) {
    const volume = readVolume(entry, name, warnings);
    if (volume?.kind === "volume") service.volumes = [...(service.volumes ?? []), volume.entry];
    if (volume?.kind === "bind") service.binds = [...(service.binds ?? []), volume.entry];
    if (volume?.kind === "file") service.files = [...(service.files ?? []), volume.entry];
  }
  const devices = stringList(raw.devices);
  if (devices.length) service.devices = devices;
  if (Array.isArray(raw.depends_on)) {
    service.depends_on = Object.fromEntries(
      raw.depends_on.map((other) => [text(other), "service_started"]),
    );
  } else if (isObject(raw.depends_on)) {
    service.depends_on = Object.fromEntries(
      Object.entries(raw.depends_on).map(([other, how]) => {
        const condition = isObject(how) ? (how.condition as DependsOnCondition) : undefined;
        return [other, condition && CONDITIONS.includes(condition) ? condition : "service_started"];
      }),
    );
  }
  if (raw.restart !== undefined) {
    const restart = text(raw.restart).split(":")[0] as RestartPolicy;
    if (RESTARTS.includes(restart)) service.restart = restart;
    else
      warnings.push(
        `${name}: restart ${text(raw.restart)} is not supported; unless-stopped is used.`,
      );
  }
  const healthcheck = readHealthcheck(raw.healthcheck);
  if (healthcheck) service.healthcheck = healthcheck;
  const limits =
    isObject(raw.deploy) && isObject(raw.deploy.resources)
      ? raw.deploy.resources.limits
      : undefined;
  if (isObject(limits)) {
    const resources = prune({
      cpu_millis:
        limits.cpus !== undefined ? Math.round(Number(limits.cpus) * 1000) || undefined : undefined,
      memory_mb: limits.memory !== undefined ? parseMemory(limits.memory) : undefined,
    });
    if (Object.keys(resources).length) service.resources = resources;
  }
  if (isObject(raw.deploy) && Object.keys(raw.deploy).some((key) => key !== "resources")) {
    warnings.push(`${name}: deploy settings other than resource limits were left out.`);
  }
  const networks = Array.isArray(raw.networks)
    ? raw.networks.map(text)
    : isObject(raw.networks)
      ? Object.keys(raw.networks)
      : [];
  if (networks.length) service.networks = networks;
  if (raw.network_mode !== undefined) {
    if (raw.network_mode === "host") service.network_mode = "host";
    else
      warnings.push(
        `${name}: network_mode ${text(raw.network_mode)} is not supported and was left out.`,
      );
  }
  if (raw.privileged === true) service.privileged = true;
  if (raw.shm_size !== undefined && raw.shm_size !== null) {
    const mb = parseMemory(raw.shm_size);
    if (mb !== undefined) service.shm_size_mb = mb;
    else warnings.push(`${name}: shm_size ${text(raw.shm_size)} is not a size and was left out.`);
  }
  return service;
}

const SETTING_TYPES: readonly string[] = ["text", "number", "switch", "choice", "password"];

/** Options as a list of values, or as value: label. */
function readOptions(raw: unknown): AppSetting["options"] {
  if (Array.isArray(raw)) return raw.map((value) => ({ value: text(value), label: "" }));
  if (!isObject(raw)) return [];
  return Object.entries(raw).map(([value, label]) => ({ value, label: text(label ?? "") }));
}

/** x-meteorcloud. The server checks the values; what cannot be read is named in the warnings. */
function readPage(raw: unknown, warnings: string[]): StackPage {
  const page: StackPage = { settings: [], web: null };
  if (raw === null) return page;
  if (!isObject(raw)) {
    warnings.push("x-meteorcloud needs web: and settings: under it, and was left out.");
    return page;
  }
  if (raw.web !== undefined) {
    const web = isObject(raw.web) ? raw.web : { port: raw.web };
    const port = Number(web.port);
    if (Number.isInteger(port) && port >= 1 && port <= 65535)
      page.web = { port, service: web.service === undefined ? null : text(web.service) };
    else warnings.push("x-meteorcloud: web needs a port from 1 to 65535, and was left out.");
  }
  if (raw.settings !== undefined && raw.settings !== null && !isObject(raw.settings))
    warnings.push(
      "x-meteorcloud: write settings as NAME: {label: …} lines, not as a list. They were left out.",
    );
  for (const [name, value] of Object.entries(isObject(raw.settings) ? raw.settings : {})) {
    // NAME: Label is short for NAME: {label: Label}.
    const setting = isObject(value) ? value : { label: value };
    const type = text(setting.type ?? "text");
    if (!SETTING_TYPES.includes(type)) {
      warnings.push(
        `x-meteorcloud: ${name} has type ${type}; use ${SETTING_TYPES.join(", ")}. It was left out.`,
      );
      continue;
    }
    page.settings.push({
      name,
      label: text(setting.label ?? "") || name,
      type: type as AppSetting["type"],
      help: text(setting.help ?? ""),
      required: setting.required === true,
      default:
        setting.default === undefined || setting.default === null ? null : text(setting.default),
      options: readOptions(setting.options),
    });
  }
  return page;
}

/** Services of a Compose file. Throws with a readable message when it is not a Compose file. */
export function composeToStack(yamlText: string): StackParseResult {
  const document = parseYamlObject(yamlText);
  const warnings: string[] = [];
  if (!isObject(document.services)) {
    throw new Error("A Compose file needs a services: mapping.");
  }
  for (const key of Object.keys(document)) {
    if (TOP_LEVEL_KEYS.has(key) || key.startsWith("x-")) continue;
    warnings.push(`${key} is not supported and was left out.`);
  }
  for (const [kind, declared] of [
    ["volume", document.volumes],
    ["network", document.networks],
  ] as const) {
    if (!isObject(declared)) continue;
    for (const [name, options] of Object.entries(declared)) {
      if (isObject(options) && Object.keys(options).length) {
        warnings.push(
          `Settings of ${kind} ${name} (driver, external, …) are not supported; a plain ${kind} is used.`,
        );
      }
    }
  }
  const services = Object.entries(document.services).map(([name, raw]) =>
    readService(name, raw, warnings),
  );
  const page =
    "x-meteorcloud" in document ? readPage(document["x-meteorcloud"], warnings) : undefined;
  return { services, warnings, ...(page ? { page } : {}) };
}

// ------------------------------------------------------------ form helpers

/** Environment variables that name another service by a value that matches none. */
export function unknownServiceReferences(services: StackService[]): string[] {
  const names = new Set(services.map((service) => service.name));
  const found: string[] = [];
  for (const service of services) {
    for (const [key, value] of Object.entries(service.environment ?? {})) {
      if (!/_HOST(NAME)?$/.test(key)) continue;
      const host = value.trim();
      if (host && /^[a-z0-9][a-z0-9_-]*$/.test(host) && host !== "localhost" && !names.has(host)) {
        found.push(`${service.name}: ${key}=${host} names no service of this stack.`);
      }
    }
  }
  return found;
}

// Same names the server warns about (app/artifacts/stacks.py).
const SECRET_NAME =
  /PASSWORD|PASSWD|PASSPHRASE|SECRET|TOKEN|API_?KEY|PRIVATE_?KEY|ACCESS_?KEY|CREDENTIAL/;
// ${VAR:?message} and an empty ${VAR:-} hold no value; ${VAR:-fallback} writes the fallback into the stack.
const REFERENCE = /^\$\{[A-Za-z_][A-Za-z0-9_]*(:?\?[^}]*|:?-)?\}$/;
export const SECRET_ENV_NAME = /^[A-Za-z_][A-Za-z0-9_]*$/;

export type SecretCandidate = { service: string; name: string };

/** Whether a variable's name says that its value is a password, token or key. */
export function looksSecret(name: string): boolean {
  return SECRET_NAME.test(name.toUpperCase());
}

/** Environment values that look like secrets written in plain text. */
export function secretCandidates(services: StackService[]): SecretCandidate[] {
  const found: SecretCandidate[] = [];
  for (const service of services) {
    for (const [name, value] of Object.entries(service.environment ?? {})) {
      if (value && looksSecret(name) && !REFERENCE.test(value.trim())) {
        found.push({ service: service.name, name });
      }
    }
  }
  return found;
}

/** The name of a variable as ${NAME} can hold it: db.password is db_password. */
export function referenceName(name: string): string {
  return SECRET_ENV_NAME.test(name)
    ? name
    : name.replace(/[^A-Za-z0-9_]/g, "_").replace(/^(\d)/, "_$1");
}

/**
 * Takes a plain value out of the stack: the service reads ${SECRET} instead, and the
 * value is given with each deploy. Returns the services and the secret's name.
 */
export function moveToSecret(
  services: StackService[],
  candidate: SecretCandidate,
): { services: StackService[]; secret: string } {
  const secret = referenceName(candidate.name);
  return {
    secret,
    services: services.map((service) =>
      service.name === candidate.service && service.environment
        ? { ...service, environment: { ...service.environment, [candidate.name]: `\${${secret}}` } }
        : service,
    ),
  };
}
