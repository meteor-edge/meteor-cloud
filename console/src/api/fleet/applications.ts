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

export type ApplicationCreate = {
  slug: string;
  name: string;
  description?: string | null;
  permissions?: ApplicationPermissions;
};

export function listApplications(token: string, organizationId: string): Promise<Application[]> {
  return apiRequest<Application[]>(`/api/v1/organizations/${organizationId}/applications`, {
    token,
  });
}

export function createApplication(
  token: string,
  organizationId: string,
  body: ApplicationCreate,
): Promise<Application> {
  return apiRequest<Application>(`/api/v1/organizations/${organizationId}/applications`, {
    token,
    method: "POST",
    body,
  });
}

export function updateApplication(
  token: string,
  organizationId: string,
  applicationId: string,
  body: { enabled?: boolean; name?: string; permissions?: ApplicationPermissions },
): Promise<Application> {
  return apiRequest<Application>(
    `/api/v1/organizations/${organizationId}/applications/${applicationId}`,
    { token, method: "PATCH", body },
  );
}

/** Streams the application may publish, without wildcard patterns. */
export const publishedStreams = (app: Application | undefined): string[] =>
  (app?.permissions.publish ?? []).filter((s) => typeof s === "string" && !/[*#+>]/.test(s));
