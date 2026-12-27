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

/** `other_artifacts`: other apps on devices that run as the same application. */
export type ArtifactApplication = Application & { other_artifacts: string[] };

/** The applications an artifact runs as, in any version. Empty: never deployed, or it needs none. */
export function listArtifactApplications(
  token: string,
  organizationId: string,
  artifactId: string,
): Promise<ArtifactApplication[]> {
  return apiRequest<ArtifactApplication[]>(
    `/api/v1/organizations/${organizationId}/applications/by-artifact/${artifactId}`,
    { token },
  );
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
