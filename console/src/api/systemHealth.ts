import { apiRequest } from "@/api/http";

/** `problem`: runs, but says it cannot do its work. `off`: not switched on for this installation. */
export type ServiceStatus = "working" | "problem" | "down" | "off";

export type ServiceHealth = {
  key: string;
  name: string;
  technical_name: string;
  description: string;
  /** What stops working without it. */
  impact: string;
  status: ServiceStatus;
};

export type SystemHealth = {
  checked_at: string;
  services: ServiceHealth[];
};

export function getSystemHealth(token: string): Promise<SystemHealth> {
  return apiRequest<SystemHealth>("/api/v1/system/services", { token });
}

export type UptimeDay = {
  /** UTC date. */
  day: string;
  /** null: nothing was checked that day. */
  percent: number | null;
};

export type ServiceUptime = { key: string; percent: number | null; days: UptimeDay[] };

export type Incident = {
  id: string;
  service_key: string;
  name: string;
  started_at: string;
  ended_at: string | null;
};

export type SystemUptime = {
  monitoring: boolean;
  services: ServiceUptime[];
  incidents: Incident[];
};

export type AlertChannelKind = "email" | "telegram" | "slack" | "webhook";

export type AlertChannel = {
  id: string;
  kind: AlertChannelKind;
  label: string;
  created_at: string;
};

export type NewAlertChannel = {
  kind: AlertChannelKind;
  recipients?: string[];
  chat_id?: string;
  secret?: string;
  url?: string;
};

export function getSystemUptime(token: string, days: number): Promise<SystemUptime> {
  return apiRequest<SystemUptime>(`/api/v1/system/uptime?days=${days}`, { token });
}

export function listAlertChannels(
  token: string,
): Promise<{ email_available: boolean; channels: AlertChannel[] }> {
  return apiRequest("/api/v1/system/alert-channels", { token });
}

export function addAlertChannel(token: string, body: NewAlertChannel): Promise<AlertChannel> {
  return apiRequest<AlertChannel>("/api/v1/system/alert-channels", { method: "POST", token, body });
}

export function deleteAlertChannel(token: string, id: string): Promise<void> {
  return apiRequest<void>(`/api/v1/system/alert-channels/${id}`, { method: "DELETE", token });
}

export function testAlertChannel(
  token: string,
  id: string,
): Promise<{ delivered: boolean; error: string | null }> {
  return apiRequest(`/api/v1/system/alert-channels/${id}/test`, { method: "POST", token });
}
