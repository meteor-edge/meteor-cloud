import { apiRequest } from "@/api/http";
import type { TelemetryRange, TelemetrySeries } from "@/api/fleet/telemetry";

export type AppStream = {
  application_id: string;
  /** Slug the events were sent with. */
  application: string;
  /** Current application name, or "Removed app". */
  application_name: string;
  stream: string;
  fields: string[];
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
