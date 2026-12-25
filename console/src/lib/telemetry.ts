import type { FleetOnlineHistory } from "@/api/fleet/history";
import type { TelemetryPoint, TelemetrySeries } from "@/api/fleet/telemetry";

/** Splits the series where buckets are missing (device offline), so a gap is not drawn as a line. */
export function splitSegments(points: TelemetryPoint[], bucketSeconds: number): TelemetryPoint[][] {
  const out: TelemetryPoint[][] = [];
  let current: TelemetryPoint[] = [];
  let last = -Infinity;
  const maxGap = bucketSeconds * 1000 * 1.5;
  for (const p of points) {
    const t = Date.parse(p.t);
    if (current.length && t - last > maxGap) {
      out.push(current);
      current = [];
    }
    current.push(p);
    last = t;
  }
  if (current.length) {
    out.push(current);
  }
  return out;
}

/** Every bucket of the window, with 0 where no device reported (the data plane omits empty buckets). */
export function fillBuckets(data: FleetOnlineHistory): { t: number; devices: number }[] {
  const step = data.bucket_seconds * 1000;
  if (step <= 0) {
    return data.buckets.map((b) => ({ t: Date.parse(b.t), devices: b.devices }));
  }
  const counts = new Map(data.buckets.map((b) => [Date.parse(b.t), b.devices]));
  const first = Math.floor(Date.parse(data.start) / step) * step;
  const out: { t: number; devices: number }[] = [];
  for (let t = first; t < Date.parse(data.end); t += step) {
    out.push({ t, devices: counts.get(t) ?? 0 });
  }
  return out;
}

/** How a chart shows one metric. */
export type MetricSpec = {
  name: string;
  label: string;
  unit: string;
  /** Fixed domain, or null to fit the data. */
  domain: [number, number] | null;
  digits: number;
  /** Lowest axis value of a fitted domain. */
  floor?: number;
  /** Decimals of non-integer axis labels (default 1). */
  tickDigits?: number;
};

const compact = new Intl.NumberFormat(undefined, { notation: "compact", maximumFractionDigits: 1 });

/** An axis label: short for large numbers, enough decimals for small steps. */
export function formatAxisValue(value: number, spec: MetricSpec): string {
  if (Math.abs(value) >= 10_000) return compact.format(value);
  if (Number.isInteger(value)) return String(value);
  return value.toFixed(spec.tickDigits ?? 1);
}

/** Rounds a span to 1, 2 or 5 times a power of ten. */
function niceStep(span: number): number {
  const raw = Math.max(span, Number.EPSILON) / 4;
  const power = 10 ** Math.floor(Math.log10(raw));
  const unit = raw / power;
  return (unit <= 1 ? 1 : unit <= 2 ? 2 : unit <= 5 ? 5 : 10) * power;
}

/** A spec for a field the platform knows nothing about: fit the axis and digits to the data. */
export function fieldSpec(field: string, series: TelemetrySeries | undefined): MetricSpec {
  let lo = Infinity;
  let hi = -Infinity;
  for (const p of series?.points ?? []) {
    lo = Math.min(lo, p.min);
    hi = Math.max(hi, p.max);
  }
  if (!Number.isFinite(lo)) {
    return { name: field, label: field, unit: "", domain: [0, 1], digits: 1 };
  }
  const step = niceStep(hi - lo || Math.abs(hi) || 1);
  let low = Math.floor(lo / step) * step;
  let high = Math.ceil(hi / step) * step;
  if (low === high) {
    low -= step;
    high += step;
  }
  if (lo >= 0 && low < 0) low = 0;
  const magnitude = Math.max(Math.abs(lo), Math.abs(hi));
  // Enough decimals that values one step apart read differently.
  const stepDigits = Math.max(0, -Math.floor(Math.log10(step)));
  const digits = Math.min(6, Math.max(magnitude >= 100 ? 0 : magnitude >= 1 ? 1 : 3, stepDigits));
  return {
    name: field,
    label: field,
    unit: "",
    domain: [low, high],
    digits,
    tickDigits: Math.min(6, stepDigits + 1),
  };
}

export type AlertDevices = {
  device?: string[];
  group?: string;
  all?: boolean;
  combine?: "average" | "total";
};

/** The rule editor, filled in for an alarm on a device reading or a field of an app stream. */
export function createAlertLink(
  organizationId: string,
  stream: { application_id: string; stream: string } | null,
  field: string,
  series?: TelemetrySeries,
  /** The devices the numbers come from; the person can widen it. */
  devices: AlertDevices = {},
): string {
  const highs = (series?.points ?? []).map((p) => p.max).filter(Number.isFinite);
  // Start just above the highest value seen in the range; the person adjusts it.
  const value = highs.length ? String(Math.ceil(Math.max(...highs))) : "";
  const { device, group, all, combine } = devices;
  const params = new URLSearchParams({
    ...(group && { group }),
    ...(all && { all: "1" }),
    ...(combine && { combine }),
    ...(stream && { app: stream.application_id, stream: stream.stream }),
    c: `${field}:gt:${value}`,
  });
  for (const id of device ?? []) params.append("device", id);
  return `/organizations/${organizationId}/rules/new?${params}`;
}
