import { apiRequest } from "@/api/http";

/** An application registered in the organization (SDK credentials, permissions). */
export type ApplicationPermissions = {
  /** Any stream that is not reserved; messages stay tagged with the app and device. */
  publish_any?: boolean;
  publish?: string[];
  subscribe?: string[];
  read?: string[];
  receive_commands?: boolean;
  send_commands?: string[];
};

export type Application = {
  id: string;
  organization_id: string;
  slug: string;
  name: string;
  description: string | null;
  enabled: boolean;
  permissions: ApplicationPermissions;
};

export function listApplications(token: string, organizationId: string): Promise<Application[]> {
  return apiRequest<Application[]>(`/api/v1/organizations/${organizationId}/applications`, {
    token,
  });
}

/** The application a Deploy of this artifact runs as. null: never deployed, or it needs none. */
export async function getArtifactApplication(
  token: string,
  organizationId: string,
  artifactId: string,
): Promise<Application | null> {
  const found = await apiRequest<Application[]>(
    `/api/v1/organizations/${organizationId}/applications?artifact_id=${encodeURIComponent(artifactId)}`,
    { token },
  );
  return found[0] ?? null;
}

export function updateApplication(
  token: string,
  organizationId: string,
  applicationId: string,
  body: { enabled: boolean },
): Promise<Application> {
  return apiRequest<Application>(
    `/api/v1/organizations/${organizationId}/applications/${applicationId}`,
    { token, method: "PATCH", body },
  );
}

/** Streams the application may publish, without wildcard patterns. */
export const publishedStreams = (app: Application | undefined): string[] =>
  (app?.permissions.publish ?? []).filter((s) => typeof s === "string" && !/[*#+>]/.test(s));
