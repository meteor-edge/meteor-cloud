import type { Artifact, StackSavePayload, StackUpdateOffer } from "@/api/fleet";
import type { StackService } from "@/lib/stackCompose";

/** Settings of a stack the builder does not edit, so a new version keeps them. */
export function keptStackSettings(
  spec: Record<string, unknown>,
): Pick<StackSavePayload, "health_check" | "meteorcloud"> {
  const object = (value: unknown) =>
    value && typeof value === "object" && !Array.isArray(value)
      ? (value as Record<string, unknown>)
      : undefined;
  return { health_check: object(spec.health_check), meteorcloud: object(spec.meteorcloud) };
}

/** The stack's next version with the offered images, everything else as it is. */
export function nextStackVersion(latest: Artifact, offers: StackUpdateOffer[]): StackSavePayload {
  const spec = latest.spec ?? {};
  const byService = new Map(offers.map((offer) => [offer.service, offer]));
  const services = ((spec.services as StackService[] | undefined) ?? []).map((service) => {
    const offer = byService.get(service.name);
    // Unchanged services keep their pinned digest, so they stay exactly as they were.
    return offer ? { ...service, image: offer.image, image_digest: offer.digest } : { ...service };
  });
  return {
    name: latest.name,
    project_name: typeof spec.project_name === "string" ? spec.project_name : undefined,
    services,
    env: (spec.env as Record<string, string> | undefined) ?? undefined,
    secret_env: Array.isArray(spec.secret_env) ? (spec.secret_env as string[]) : undefined,
    ...keptStackSettings(spec),
    device_type_ids: latest.device_type_ids ?? [],
    description: latest.description ?? null,
    // The stack's files stay as they are, copied on the server.
    ...keptFiles(latest),
  };
}

/** Every file of a saved stack version, kept (copied on the server, not sent again). */
export function keptFiles(latest: Artifact): Pick<StackSavePayload, "files" | "files_from"> {
  const files = (latest.spec?.files as { path: string }[] | undefined) ?? [];
  if (!files.length) return {};
  return { files: files.map((file) => ({ path: file.path, keep: true })), files_from: latest.id };
}
