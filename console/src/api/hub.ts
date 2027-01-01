import { apiRequest } from "@/api/http";

export type HubWeb = {
  service: string;
  port: number;
  label: string;
  login: "app" | "none";
  default_off: boolean;
};

export type HubApp = {
  slug: string;
  title: string;
  summary: string;
  categories: string[];
  version: string;
  maturity: "stable" | "beta";
  /** Installed only with another app (the local broker, the bridge). */
  hidden: boolean;
  license: { spdx: string; notes: string };
  homepage: string;
  architectures: string[];
  /** Installed first, in this order. */
  requires_apps: string[];
  memory_mb: number;
  disk_mb: number;
  sends_data: boolean;
  web: HubWeb | null;
  /** data: URL of the app's SVG icon. */
  icon: string;
  /** Published on this installation by a platform admin, not shipped with MeteorCloud. */
  published?: boolean;
};

export type HubTableColumn = {
  name: string;
  key: string | null;
  label: string;
  type: "string" | "integer" | "number" | "boolean" | "select";
  options: string[];
  default: unknown;
  min: number | null;
  max: number | null;
};

export type HubFormField = {
  name: string;
  label: string;
  help: string;
  type: "string" | "integer" | "number" | "boolean" | "select" | "password" | "table";
  required: boolean;
  default: unknown;
  pattern: string | null;
  min: number | null;
  max: number | null;
  max_length: number;
  options: { value: string; label: string }[];
  columns: HubTableColumn[];
  max_rows: number;
  /** Shown only while these select fields have these values. */
  show_if: Record<string, string>;
};

export type HubAppDetail = HubApp & {
  readme: string;
  license_text: string;
  form: HubFormField[];
  variants: string[];
};

export type HubDeviceFit = {
  device_id: string;
  device_name: string;
  can_install: boolean;
  reason: string | null;
  variant: string | null;
  installed_version: string | null;
  /** Its web address there was turned off or it has none: an install that asks for none keeps that. */
  web_address_off?: boolean;
};

export type HubInstallStep = {
  app: string;
  version: string;
  status: "installing" | "installed";
  artifact_id: string;
  deployment: { id: string; status: string } | null;
};

export type HubInstall = {
  app: string;
  device_id: string;
  steps: HubInstallStep[];
  /** The app's web address, when it has one. */
  url?: string | null;
  warnings: string[];
};

export type HubInstalledApp = {
  app: string;
  title: string;
  version: string;
  latest_version: string;
  device_id: string;
  device_name: string;
  workload_key: string;
  deployment_id: string;
  sync_status: string;
  /** Where an install is: downloading, installing or verifying. Older agents send none. */
  phase?: string | null;
  health: string;
  ordered_at: string;
  device_online: boolean;
  /** Stopped from the device page. */
  stopped_by_user?: boolean;
  variant: string | null;
  /** The app's web address, when it has one. */
  url: string | null;
  /** Of the web address; null when this installation does not check it. */
  certificate_status?: "ready" | "pending" | "delayed" | null;
  /** What the device runs now, when it went back after a failed update; and its reason. */
  running_version?: string | null;
  last_error?: string | null;
  /** The earlier version that worked on the device: what Roll back installs again. */
  previous_version?: string | null;
};

export type HubRollback = {
  app: string;
  device_id: string;
  version: string;
  deployment_id: string;
};

const base = (organizationId: string) => `/api/v1/organizations/${organizationId}/hub`;

export function listHubApps(token: string, organizationId: string): Promise<HubApp[]> {
  return apiRequest<HubApp[]>(`${base(organizationId)}/apps`, { token });
}

export function getHubApp(
  token: string,
  organizationId: string,
  slug: string,
): Promise<HubAppDetail> {
  return apiRequest<HubAppDetail>(`${base(organizationId)}/apps/${encodeURIComponent(slug)}`, {
    token,
  });
}

export function previewHubApp(
  token: string,
  organizationId: string,
  slug: string,
  deviceIds: string[],
): Promise<{ app: string; version: string; devices: HubDeviceFit[] }> {
  return apiRequest(`${base(organizationId)}/apps/${encodeURIComponent(slug)}/preview`, {
    token,
    body: { device_ids: deviceIds },
  });
}

export function installHubApp(
  token: string,
  organizationId: string,
  slug: string,
  deviceId: string,
  values: Record<string, unknown>,
  /**
   * A web address for the app's page; leave out for the app's default (or as it is). ``name`` is
   * only the first part: the device's public ID and the apps domain are added on the server.
   */
  web?: { enabled: boolean; hostname?: string; name?: string },
): Promise<HubInstall> {
  return apiRequest<HubInstall>(
    `${base(organizationId)}/apps/${encodeURIComponent(slug)}/install`,
    {
      token,
      body: {
        device_id: deviceId,
        values,
        ...(web
          ? {
              web: web.enabled,
              web_hostname: web.hostname?.trim() || null,
              ...(web.name?.trim() ? { web_name: web.name.trim() } : {}),
            }
          : {}),
      },
    },
  );
}

export function listHubInstalled(
  token: string,
  organizationId: string,
  deviceId?: string,
): Promise<HubInstalledApp[]> {
  const query = deviceId ? `?device_id=${encodeURIComponent(deviceId)}` : "";
  return apiRequest<HubInstalledApp[]>(`${base(organizationId)}/installed${query}`, { token });
}

export type HubInstalledDetail = {
  app: string;
  version: string;
  latest_version: string;
  device_id: string;
  device_name: string;
  deployment_id: string;
  sync_status: string;
  /** The install form as last given, without passwords. */
  values: Record<string, unknown>;
  /** Password fields with a value on the device; left empty, they keep it. */
  passwords_set: string[];
  url: string | null;
};

const deviceApp = (organizationId: string, deviceId: string, slug: string) =>
  `${base(organizationId)}/devices/${encodeURIComponent(deviceId)}/apps/${encodeURIComponent(slug)}`;

export function getHubInstalled(
  token: string,
  organizationId: string,
  deviceId: string,
  slug: string,
): Promise<HubInstalledDetail> {
  return apiRequest<HubInstalledDetail>(deviceApp(organizationId, deviceId, slug), { token });
}

export function updateHubApp(
  token: string,
  organizationId: string,
  deviceId: string,
  slug: string,
): Promise<HubInstall> {
  return apiRequest<HubInstall>(`${deviceApp(organizationId, deviceId, slug)}/update`, {
    method: "POST",
    token,
  });
}

export function rollbackHubApp(
  token: string,
  organizationId: string,
  deviceId: string,
  slug: string,
  /** The deployment the user saw: refused when the app got another one since. */
  deploymentId: string,
): Promise<HubRollback> {
  return apiRequest<HubRollback>(`${deviceApp(organizationId, deviceId, slug)}/rollback`, {
    token,
    body: { deployment_id: deploymentId },
  });
}

export function uninstallHubApp(
  token: string,
  organizationId: string,
  deviceId: string,
  slug: string,
  deleteData: boolean,
): Promise<{ app: string; device_id: string; removed: string[] }> {
  return apiRequest(`${deviceApp(organizationId, deviceId, slug)}/uninstall`, {
    token,
    body: { delete_data: deleteData },
  });
}

/** What MeteorHub shows about an app and its artifact does not have. */
export type HubListingFields = {
  category: string;
  license: string;
  license_text: string;
  homepage: string;
  /** The app's web page asks for a login itself. */
  web_login: boolean;
};

/** An artifact version and MeteorHub, for platform admins. */
export type HubListing = HubListingFields & {
  /** MeteorHub offers this version now. */
  shown: boolean;
  /** The version of this app MeteorHub offers now; null when it offers none. */
  offered_version: string | null;
  offered_artifact_id: string | null;
  /** Comes with MeteorCloud and other apps need it: always there. */
  helper: boolean;
  /** As it comes with MeteorCloud: only a new version of it can be changed. */
  built_in: boolean;
  /** What is missing before it can be shown. */
  problems: string[];
  /** Parts of the app that its form cannot show or change. */
  special_parts: string[];
  /** Ticking copies the app into the hub's organization. */
  copies: boolean;
  has_web: boolean;
  categories: string[];
};

const listing = (artifactId: string) => `/api/v1/platform/hub/artifacts/${artifactId}`;

export function getHubListing(token: string, artifactId: string): Promise<HubListing> {
  return apiRequest<HubListing>(listing(artifactId), { token });
}

/** Offers this version to every organization, or changes what MeteorHub says about it. */
export function showInHub(
  token: string,
  artifactId: string,
  fields: HubListingFields,
): Promise<HubListing> {
  const { category, license, license_text, homepage, web_login } = fields;
  return apiRequest<HubListing>(listing(artifactId), {
    token,
    method: "PUT",
    body: { category, license, license_text, homepage, web_login },
  });
}

/** No new installs. Devices that have the app keep it. */
export function hideFromHub(token: string, artifactId: string): Promise<HubListing> {
  return apiRequest<HubListing>(listing(artifactId), { token, method: "DELETE" });
}
