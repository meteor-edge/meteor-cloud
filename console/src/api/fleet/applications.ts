import { apiRequest } from "@/api/http";

/** An application registered in the organization (SDK credentials, permissions). */
export type Application = {
  id: string;
  organization_id: string;
  slug: string;
  name: string;
  description: string | null;
  enabled: boolean;
  permissions: { publish?: string[] } & Record<string, unknown>;
};

export function listApplications(token: string, organizationId: string): Promise<Application[]> {
  return apiRequest<Application[]>(`/api/v1/organizations/${organizationId}/applications`, {
    token,
  });
}

/** Streams the application may publish, without wildcard patterns. */
export const publishedStreams = (app: Application | undefined): string[] =>
  (app?.permissions.publish ?? []).filter((s) => typeof s === "string" && !/[*#+>]/.test(s));
