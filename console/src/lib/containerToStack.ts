import type { AppPage, Artifact } from "@/api/fleet";
import { defaultWorkloadName } from "@/components/deployments/deployLinks";
import { referenceName, type StackService } from "@/lib/stackCompose";

/**
 * The words of a container's command as the device reads it (shell rules, docker/shlex.go):
 * a backslash outside quotes escapes the next character, inside "…" only " and \\.
 */
export function shellWords(line: string): string[] {
  const words: string[] = [];
  let word: string | null = null;
  let quote = "";
  for (let at = 0; at < line.length; at += 1) {
    const char = line[at];
    if (quote === "'" ? char !== "'" : char === "\\") {
      if (quote === "'") word += char;
      else {
        at += 1;
        const next = line[at] ?? "";
        const kept = quote && next !== '"' && next !== "\\" ? "\\" : "";
        word = (word ?? "") + kept + next;
      }
    } else if (quote ? char === quote : char === '"' || char === "'") {
      quote = quote ? "" : char;
      word ??= "";
    } else if (!quote && /\s/.test(char)) {
      if (word !== null) words.push(word);
      word = null;
    } else word = (word ?? "") + char;
  }
  if (word !== null) words.push(word);
  return words;
}

const strings = (value: unknown): string[] => (Array.isArray(value) ? value.map(String) : []);
const RESTARTS = ["no", "always", "on-failure", "unless-stopped"];

/** The ${NAME} of each secret; db.key and db-key do not become the same one. */
function secretReferences(secrets: string[], others: string[]): Map<string, string> {
  const taken = new Set([...others, ...secrets]);
  const references = new Map<string, string>();
  for (const secret of secrets) {
    const base = referenceName(secret);
    let reference = base;
    if (base !== secret)
      for (let number = 2; taken.has(reference); number += 1) reference = `${base}_${number}`;
    taken.add(reference);
    references.set(secret, reference);
  }
  return references;
}

/**
 * An app of one container as the first service of a multi-container app, so another container or
 * files can be added. What a Deploy asks for stays asked: the service reads it as ${NAME}.
 */
export function containerToStack(
  artifact: Artifact,
  page: AppPage,
): {
  service: StackService;
  page: AppPage;
  secretEnv: string[];
  /** Values of the ${NAME}s that a Deploy can leave as they are. */
  env: Record<string, string>;
} {
  const spec = artifact.spec ?? {};
  const name = defaultWorkloadName(artifact.name)
    .replace(/[^a-z0-9_-]+/g, "-")
    .replace(/^[^a-z0-9]+/, "");
  const secrets = secretReferences(
    strings(spec.secret_env),
    page.settings.map((setting) => setting.name),
  );
  const given = (spec.env ?? {}) as Record<string, unknown>;
  const env: Record<string, string> = {};
  const environment: Record<string, string> = {};
  for (const [key, value] of Object.entries(given)) {
    // A literal $ would start a reference in a Compose file.
    environment[key] = String(value).replace(/\$/g, "$$$$");
  }
  for (const { name: key, type } of page.settings) {
    environment[key] = `\${${key}}`;
    if (type !== "password" && given[key] !== undefined) env[key] = String(given[key]);
  }
  for (const [key, reference] of secrets) environment[key] = `\${${reference}}`;
  const command = typeof spec.command === "string" ? shellWords(spec.command) : [];
  const service: StackService = { name: name || "app", image: artifact.image_ref ?? "" };
  if (Object.keys(environment).length) service.environment = environment;
  if (command.length) service.command = command.map((word) => word.replace(/\$/g, "$$$$"));
  for (const field of ["ports", "volumes", "devices", "binds"] as const) {
    const values = strings(spec[field]);
    if (values.length) service[field] = values;
  }
  if (spec.privileged === true) service.privileged = true;
  if (spec.resources) service.resources = spec.resources as StackService["resources"];
  // "on-failure:3" also counts the tries, which a stack cannot; empty is never.
  if (spec.restart !== undefined) {
    const restart = String(spec.restart || "no").split(":")[0];
    if (RESTARTS.includes(restart)) service.restart = restart as StackService["restart"];
  }
  return {
    service,
    page: { ...page, web: page.web ? { ...page.web, service: service.name } : null },
    secretEnv: [...secrets.values()],
    env,
  };
}
