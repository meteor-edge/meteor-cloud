import type { AppPage, Artifact } from "@/api/fleet";
import { defaultWorkloadName } from "@/components/deployments/deployLinks";
import { SECRET_ENV_NAME, splitCommand, type StackService } from "@/lib/stackCompose";

const strings = (value: unknown): string[] => (Array.isArray(value) ? value.map(String) : []);
const RESTARTS = ["no", "always", "on-failure", "unless-stopped"];

/**
 * An app of one container as the first service of a multi-container app, so another container or
 * files can be added. What a Deploy asks for stays asked: the service reads it as ${NAME}.
 */
export function containerToStack(
  artifact: Artifact,
  page: AppPage,
): { service: StackService; page: AppPage; secretEnv: string[] } {
  const spec = artifact.spec ?? {};
  const name = defaultWorkloadName(artifact.name)
    .replace(/[^a-z0-9_-]+/g, "-")
    .replace(/^[^a-z0-9]+/, "");
  const secrets = strings(spec.secret_env);
  // A stack asks for ${NAME}s, which take fewer characters than a container's variables.
  const settings = page.settings.filter((setting) => SECRET_ENV_NAME.test(setting.name));
  const environment: Record<string, string> = {};
  for (const [key, value] of Object.entries((spec.env ?? {}) as Record<string, unknown>)) {
    // A literal $ would start a reference in a Compose file.
    environment[key] = String(value).replace(/\$/g, "$$$$");
  }
  for (const key of [...settings.map((setting) => setting.name), ...secrets])
    environment[key] = `\${${key}}`;
  const command = typeof spec.command === "string" ? splitCommand(spec.command) : [];
  const service: StackService = { name: name || "app", image: artifact.image_ref ?? "" };
  if (Object.keys(environment).length) service.environment = environment;
  if (command.length) service.command = command.map((word) => word.replace(/\$/g, "$$$$"));
  for (const field of ["ports", "volumes", "devices", "binds"] as const) {
    const values = strings(spec[field]);
    if (values.length) service[field] = values;
  }
  if (spec.privileged === true) service.privileged = true;
  if (spec.resources) service.resources = spec.resources as StackService["resources"];
  if (RESTARTS.includes(String(spec.restart)))
    service.restart = spec.restart as StackService["restart"];
  return {
    service,
    page: { ...page, settings, web: page.web ? { ...page.web, service: service.name } : null },
    secretEnv: secrets,
  };
}
