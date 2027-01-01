import { apiDownload, apiRequest, apiUpload } from "@/api/http";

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

/** A hub app a platform admin published (the whole installation, not one organization). */
export type PublishedHubApp = {
  slug: string;
  title: string;
  version: string;
  listed: boolean;
  /** A newer version of an app that comes with MeteorCloud: Remove goes back to that one. */
  builtin: boolean;
  size_bytes: number;
  checksum_sha256: string;
  installed_on: number;
  updated_at: string;
};

const platformBase = "/api/v1/platform/hub/apps";

export function listPublishedHubApps(token: string): Promise<PublishedHubApp[]> {
  return apiRequest<PublishedHubApp[]>(platformBase, { token });
}

export function publishHubApp(token: string, file: File): Promise<PublishedHubApp> {
  const form = new FormData();
  form.set("file", file, file.name);
  return apiUpload<PublishedHubApp>(platformBase, token, form);
}

export function setPublishedHubAppListed(
  token: string,
  slug: string,
  listed: boolean,
): Promise<PublishedHubApp> {
  return apiRequest<PublishedHubApp>(`${platformBase}/${encodeURIComponent(slug)}`, {
    token,
    method: "PATCH",
    body: { listed },
  });
}

/** Removes the version the admin saw, not one that was published since. */
export function removePublishedHubApp(token: string, slug: string, version: string): Promise<void> {
  const query = new URLSearchParams({ version });
  return apiRequest<void>(`${platformBase}/${encodeURIComponent(slug)}?${query}`, {
    token,
    method: "DELETE",
  });
}

/** One file of an app: text, or base64 when it is no text file. */
export type HubAppFile = { path: string; text?: string | null; base64?: string | null };
export type HubAppSource = {
  slug: string;
  version: string;
  builtin: boolean;
  files: HubAppFile[];
};
/** The form for a new app; MeteorCloud writes its files from it. */
export type HubAppDraft = {
  title: string;
  summary: string;
  homepage: string;
  license: string;
  image: string;
  architectures: string[];
  memory_mb: number;
  web_port: number | null;
  device_port: number | null;
  web_login: boolean;
  data_folders: string[];
  environment: { name: string; value: string }[];
};

export function getHubAppFiles(token: string, slug: string): Promise<HubAppSource> {
  return apiRequest<HubAppSource>(`${platformBase}/${encodeURIComponent(slug)}/files`, { token });
}

export function downloadHubApp(token: string, slug: string): Promise<void> {
  const path = `${platformBase}/${encodeURIComponent(slug)}/archive`;
  return apiDownload(path, token, `${slug}.zip`);
}

export function draftHubApp(token: string, draft: HubAppDraft): Promise<HubAppSource> {
  return apiRequest<HubAppSource>(`${platformBase}/draft`, { token, body: draft });
}

export function publishHubAppFiles(token: string, files: HubAppFile[]): Promise<PublishedHubApp> {
  return apiRequest<PublishedHubApp>(`${platformBase}/files`, { token, body: { files } });
}
