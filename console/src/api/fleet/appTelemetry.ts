import { ApiError, apiRequest, type ApiErrorBody } from "@/api/http";
import { resolveApiBaseUrl } from "@/lib/apiBase";
import type { TelemetryRange, TelemetrySeries } from "@/api/fleet/telemetry";

/** A numeric field, as people read it, with its newest value in the range. */
export type AppMetric = {
  name: string;
  label: string;
  unit: string;
  value: number | null;
  at: string | null;
};

export type AppStream = {
  application_id: string;
  /** Slug the events were sent with. */
  application: string;
  /** Current application name, or "Removed app". */
  application_name: string;
  stream: string;
  fields: string[];
  /** Absent from a control plane before this one. */
  metrics?: AppMetric[];
  more_fields: number;
  last_seen: string;
};

export type DeviceAppStreams = {
  device_id: string;
  range: TelemetryRange;
  since: string;
  streams: AppStream[];
  more_streams: number;
};

export type DeviceAppTelemetry = {
  device_id: string;
  application_id: string;
  stream: string;
  range: TelemetryRange;
  start: string;
  end: string;
  bucket_seconds: number;
  series: TelemetrySeries[];
};

/** Streams and numeric fields that applications on the device sent in the range. */
export function getDeviceAppStreams(
  token: string,
  organizationId: string,
  deviceId: string,
  range: TelemetryRange,
): Promise<DeviceAppStreams> {
  return apiRequest<DeviceAppStreams>(
    `/api/v1/organizations/${organizationId}/devices/${deviceId}/app-streams?range=${range}`,
    { token },
  );
}

/** History of fields of one application stream on the device (up to 16 fields). */
export function getDeviceAppTelemetry(
  token: string,
  organizationId: string,
  deviceId: string,
  params: { applicationId: string; stream: string; fields: string[]; range: TelemetryRange },
): Promise<DeviceAppTelemetry> {
  const query = new URLSearchParams({
    application_id: params.applicationId,
    stream: params.stream,
    fields: params.fields.join(","),
    range: params.range,
  });
  return apiRequest<DeviceAppTelemetry>(
    `/api/v1/organizations/${organizationId}/devices/${deviceId}/app-telemetry?${query}`,
    { token },
  );
}

/**
 * Raw values of fields of one application stream as a CSV file: a `time`
 * column (UTC), then one column per field, one row per event in the range
 * or between two moments (ISO 8601 with an offset, at most 31 days apart).
 */
export async function downloadDeviceAppTelemetryCsv(
  token: string,
  organizationId: string,
  deviceId: string,
  params: { applicationId: string; stream: string; fields: string[] } & (
    { range: TelemetryRange } | { start: string; end: string }
  ),
): Promise<{ blob: Blob; fileName: string }> {
  const query = new URLSearchParams({
    application_id: params.applicationId,
    stream: params.stream,
    fields: params.fields.join(","),
    ...("range" in params ? { range: params.range } : { start: params.start, end: params.end }),
  });
  const response = await fetch(
    `${resolveApiBaseUrl()}/api/v1/organizations/${organizationId}/devices/${deviceId}/app-telemetry.csv?${query}`,
    { headers: { Authorization: `Bearer ${token}` } },
  );
  if (!response.ok) {
    let body: ApiErrorBody | null = null;
    try {
      body = (await response.json()) as ApiErrorBody;
    } catch {
      // not JSON
    }
    throw new ApiError(
      response.status,
      body?.error?.code ?? "download_failed",
      body?.error?.message ?? `Download failed with status ${response.status}`,
    );
  }
  const disposition = response.headers.get("Content-Disposition") ?? "";
  const fileName = /filename="([^"]+)"/.exec(disposition)?.[1] ?? `${params.stream}.csv`;
  return { blob: await response.blob(), fileName };
}
