import type { TelemetryPoint, TelemetryRange } from "@/api/fleet/telemetry";
import { apiRequest } from "@/api/http";

/** A device reading, or a numeric field of an application's stream. */
export type MetricRef = {
  source: "device" | "app";
  application_id: string | null;
  stream: string;
  name: string;
};

export type PanelType = "line" | "number" | "table";

/** How several devices become one value. */
export type Aggregate = "average" | "highest" | "lowest" | "total";

/** `dashboard`: what is chosen at the top of the page, a device, a group or all devices. */
export type PanelDevices = {
  mode: "dashboard" | "devices" | "group" | "all";
  device_ids: string[];
  device_group_id: string | null;
};

export type Panel = {
  id: string;
  /** Empty: named after its metrics. */
  title: string;
  type: PanelType;
  metrics: MetricRef[];
  devices: PanelDevices;
  combine: boolean;
  /** What one line or number says of several devices; null: what suits the metric. */
  aggregate: Aggregate | null;
  sort: "highest" | "lowest";
  /** null: the unit guessed from the metric's name. */
  unit: string | null;
  width: 1 | 2;
};

export type DashboardSummary = {
  id: string;
  name: string;
  panel_count: number;
  updated_at: string;
  updated_by_name: string | null;
};

export type DashboardInput = {
  name: string;
  panels: Panel[];
  /** What the dashboard opens on: one of the three. */
  default_device_id: string | null;
  default_device_group_id: string | null;
  default_all_devices: boolean;
};

export type Dashboard = DashboardInput & {
  id: string;
  organization_id: string;
  version: number;
  created_at: string;
  updated_at: string;
};

export type PanelDevice = { device_id: string; device_name: string; value: number };

export type PanelMetric = {
  label: string;
  unit: string;
  /** The unit as far as it is known, whatever the panel shows. */
  base_unit?: string;
  /** How many devices have a value of this metric. */
  devices: number;
  application_name: string;
  /** How several devices were combined; null: they were not. */
  aggregate: Aggregate | null;
  /** The devices with the highest and the lowest newest value, of several. */
  highest: PanelDevice | null;
  lowest: PanelDevice | null;
};
export type PanelValue = { value: number; at: string };

export type PanelSeries = {
  /** Index in `metrics`. */
  metric: number;
  /** null: all devices combined. */
  device_id: string | null;
  device_name: string;
  /** devices: how many of several combined ones count in this step, quiet ones too. */
  points: (TelemetryPoint & { devices?: number | null })[];
};

/** What to look at: up to now, or whole days (`YYYY-MM-DD`, the last one included). */
export type DashboardRange = TelemetryRange | { from: string; to: string };

/** Days metrics are kept; null: forever. */
export type MetricRetention = {
  device_days: number | null;
  /** Older device readings are summaries of an hour. */
  device_minute_days: number | null;
  app_days: number | null;
};

export type PanelData = {
  /** null: a start and an end were asked for. */
  range: TelemetryRange | null;
  start: string;
  end: string;
  bucket_seconds: number;
  metrics: PanelMetric[];
  devices_total: number;
  devices_reporting: number;
  devices_shown: number;
  series: PanelSeries[];
  value: PanelValue | null;
  rows: { device_id: string; device_name: string; values: (PanelValue | null)[] }[];
};

const base = (organizationId: string) => `/api/v1/organizations/${organizationId}`;

export function listDashboards(token: string, organizationId: string): Promise<DashboardSummary[]> {
  return apiRequest(`${base(organizationId)}/dashboards`, { token });
}

export function getDashboard(
  token: string,
  organizationId: string,
  dashboardId: string,
): Promise<Dashboard> {
  return apiRequest(`${base(organizationId)}/dashboards/${dashboardId}`, { token });
}

/** What is chosen on the dashboard, for a panel that follows it. */
export type PanelDataScope = {
  device_id?: string | null;
  device_group_id?: string | null;
  all_devices?: boolean;
  show?: Aggregate | "each";
};

/** What a panel shows now. The panel travels in the request, so an unsaved one works too. */
export function getPanelData(
  token: string,
  organizationId: string,
  body: { panel: Panel } & PanelDataScope &
    ({ range: TelemetryRange } | { start: string; end: string }),
): Promise<PanelData> {
  return apiRequest(`${base(organizationId)}/dashboards/panel-data`, { token, body });
}

export function createDashboard(
  token: string,
  organizationId: string,
  body: DashboardInput,
): Promise<Dashboard> {
  return apiRequest(`${base(organizationId)}/dashboards`, { token, body });
}

/** `version` is the one the edit started from: 409 `dashboard_changed` if someone saved since. */
export function updateDashboard(
  token: string,
  organizationId: string,
  dashboardId: string,
  body: DashboardInput & { version: number },
): Promise<Dashboard> {
  return apiRequest(`${base(organizationId)}/dashboards/${dashboardId}`, {
    method: "PUT",
    token,
    body,
  });
}

export function deleteDashboard(
  token: string,
  organizationId: string,
  dashboardId: string,
): Promise<void> {
  return apiRequest(`${base(organizationId)}/dashboards/${dashboardId}`, {
    method: "DELETE",
    token,
  });
}

export type MetricInfo = MetricRef & {
  label: string;
  unit: string;
  /** Empty for a device reading. */
  application_name: string;
  devices: number;
  last_seen: string;
};

/** Metrics seen in the last 30 days, on one device or on all the caller may read. */
export function listMetrics(
  token: string,
  organizationId: string,
  options: {
    search?: string;
    deviceId?: string | null;
    groupId?: string | null;
    source?: "device" | "app";
    applicationId?: string;
    limit?: number;
  } = {},
): Promise<{ metrics: MetricInfo[]; more: number }> {
  const params = new URLSearchParams();
  if (options.search) params.set("search", options.search);
  if (options.deviceId) params.set("device_id", options.deviceId);
  if (options.groupId) params.set("device_group_id", options.groupId);
  if (options.source) params.set("source", options.source);
  if (options.applicationId) params.set("application_id", options.applicationId);
  if (options.limit) params.set("limit", String(options.limit));
  return apiRequest(`${base(organizationId)}/metrics?${params}`, { token });
}

export function getMetricRetention(
  token: string,
  organizationId: string,
): Promise<MetricRetention> {
  return apiRequest(`${base(organizationId)}/metrics/retention`, { token });
}
