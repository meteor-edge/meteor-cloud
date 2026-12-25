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

/** `dashboard`: the device chosen at the top of the page. */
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
  default_device_id: string | null;
};

export type Dashboard = DashboardInput & {
  id: string;
  organization_id: string;
  version: number;
  created_at: string;
  updated_at: string;
};

export type PanelMetric = { label: string; unit: string; application_name: string };
export type PanelValue = { value: number; at: string };

export type PanelSeries = {
  /** Index in `metrics`. */
  metric: number;
  /** null: all devices combined. */
  device_id: string | null;
  device_name: string;
  points: TelemetryPoint[];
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

/** What a panel shows now. The panel travels in the request, so an unsaved one works too. */
export function getPanelData(
  token: string,
  organizationId: string,
  body: { panel: Panel; device_id: string | null } & (
    { range: TelemetryRange } | { start: string; end: string }
  ),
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
  options: { search?: string; deviceId?: string | null; limit?: number } = {},
): Promise<{ metrics: MetricInfo[]; more: number }> {
  const params = new URLSearchParams();
  if (options.search) params.set("search", options.search);
  if (options.deviceId) params.set("device_id", options.deviceId);
  if (options.limit) params.set("limit", String(options.limit));
  return apiRequest(`${base(organizationId)}/metrics?${params}`, { token });
}

export function getMetricRetention(
  token: string,
  organizationId: string,
): Promise<MetricRetention> {
  return apiRequest(`${base(organizationId)}/metrics/retention`, { token });
}
