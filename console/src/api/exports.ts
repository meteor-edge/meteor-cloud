import { apiRequest } from "@/api/http";

/** Data exports of app data to the organization's own S3-compatible bucket (docs/data-plane/exports.md). */

export type DestinationConnection = {
  endpoint_url: string;
  region: string;
  bucket: string;
  prefix: string;
  path_style: boolean;
  access_key_id: string;
  secret_access_key: string;
};

/** A saved bucket. The secret key is never returned. */
export type Destination = Omit<DestinationConnection, "secret_access_key"> & {
  id: string;
  organization_id: string;
  name: string;
  kind: string;
  last_tested_at: string | null;
  last_test_ok: boolean | null;
  last_test_error: string | null;
  created_at: string;
  updated_at: string;
};

export type ConnectionTestResult = { ok: boolean; error: string | null };

export type ExportSchedule = "hourly" | "daily";
/** Data file format: Parquet, or gzipped CSV with a header row. */
export type ExportFormat = "parquet" | "csv";
export type ExportState = "draft" | "active" | "paused" | "failing";
export type ColumnType = "string" | "int64" | "float64" | "bool" | "timestamp";

/** A payload field written as its own column `data_<name>`; `hash` writes a salted SHA-256 instead. */
export type ExportColumn = { name: string; path: string; type: ColumnType; hash: boolean };

export type DataExport = {
  id: string;
  organization_id: string;
  destination_id: string;
  name: string;
  application_ids: string[];
  streams: string[];
  schedule: ExportSchedule;
  format: ExportFormat;
  columns: ExportColumn[];
  include_data: boolean;
  state: ExportState;
  start_at: string;
  exported_until: string | null;
  last_success_at: string | null;
  last_error: string | null;
  last_error_at: string | null;
  rows_total: number;
  bytes_total: number;
  files_total: number;
  generation: number;
  created_at: string;
  updated_at: string;
};

export type ExportCreate = {
  name: string;
  destination_id: string;
  application_ids: string[];
  streams: string[];
  schedule: ExportSchedule;
  format: ExportFormat;
  columns: ExportColumn[];
  include_data: boolean;
  start_at?: string;
  activate: boolean;
};

const base = (organizationId: string) => `/api/v1/organizations/${organizationId}`;

export function getExportCapabilities(
  token: string,
  organizationId: string,
): Promise<{ available: boolean }> {
  return apiRequest(`${base(organizationId)}/exports/capabilities`, { token });
}

export function listDestinations(token: string, organizationId: string): Promise<Destination[]> {
  return apiRequest(`${base(organizationId)}/export-destinations`, { token });
}

export function createDestination(
  token: string,
  organizationId: string,
  body: DestinationConnection & { name: string },
): Promise<Destination> {
  return apiRequest(`${base(organizationId)}/export-destinations`, {
    token,
    method: "POST",
    body,
  });
}

/** Tests a bucket without saving it. */
export function testConnection(
  token: string,
  organizationId: string,
  body: DestinationConnection,
): Promise<ConnectionTestResult> {
  return apiRequest(`${base(organizationId)}/export-destinations/test`, {
    token,
    method: "POST",
    body,
  });
}

export function retestDestination(
  token: string,
  organizationId: string,
  destinationId: string,
): Promise<ConnectionTestResult> {
  return apiRequest(`${base(organizationId)}/export-destinations/${destinationId}/test`, {
    token,
    method: "POST",
  });
}

export function deleteDestination(
  token: string,
  organizationId: string,
  destinationId: string,
): Promise<void> {
  return apiRequest(`${base(organizationId)}/export-destinations/${destinationId}`, {
    token,
    method: "DELETE",
  });
}

export function listExports(token: string, organizationId: string): Promise<DataExport[]> {
  return apiRequest(`${base(organizationId)}/exports`, { token });
}

export function createExport(
  token: string,
  organizationId: string,
  body: ExportCreate,
): Promise<DataExport> {
  return apiRequest(`${base(organizationId)}/exports`, { token, method: "POST", body });
}

export function exportAction(
  token: string,
  organizationId: string,
  exportId: string,
  action: "activate" | "pause",
): Promise<DataExport> {
  return apiRequest(`${base(organizationId)}/exports/${exportId}/${action}`, {
    token,
    method: "POST",
  });
}

/** Writes every window from `from` on again (replaces those files in the bucket). */
export function reexport(
  token: string,
  organizationId: string,
  exportId: string,
  from: string,
): Promise<DataExport> {
  return apiRequest(`${base(organizationId)}/exports/${exportId}/reexport`, {
    token,
    method: "POST",
    body: { from },
  });
}

export function deleteExport(
  token: string,
  organizationId: string,
  exportId: string,
): Promise<void> {
  return apiRequest(`${base(organizationId)}/exports/${exportId}`, { token, method: "DELETE" });
}
