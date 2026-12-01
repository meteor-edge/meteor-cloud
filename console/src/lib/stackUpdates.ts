import type { Artifact, StackSavePayload, StackUpdateOffer } from "@/api/fleet";
import type { StackService } from "@/lib/stackCompose";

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
    device_type_ids: latest.device_type_ids ?? [],
    description: latest.description ?? null,
  };
}
