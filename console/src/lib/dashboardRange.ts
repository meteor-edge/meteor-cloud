import type { DashboardRange, MetricRetention, Panel } from "@/api/dashboards";
import type { TelemetryRange } from "@/api/fleet/telemetry";

const PRESETS: TelemetryRange[] = ["1h", "6h", "24h", "7d", "30d"];

const pad = (n: number) => String(n).padStart(2, "0");

/** The person's calendar day of a moment, as a date field writes it. */
export function toDay(date: Date): string {
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`;
}

/** Midnight at the start of a day, where the person is. */
function startOfDay(day: string): Date {
  return new Date(`${day}T00:00:00`);
}

export function addDays(day: string, days: number): string {
  const date = startOfDay(day);
  date.setDate(date.getDate() + days);
  return toDay(date);
}

function isDay(value: string | null): value is string {
  // Written back it must be the same: a Date makes 3 March of 31 February.
  return Boolean(value && /^20\d{2}-/.test(value) && toDay(startOfDay(value)) === value);
}

/** The range in a dashboard's address. Anything unreadable is the last 24 hours. */
export function rangeFromParams(params: URLSearchParams): DashboardRange {
  const from = params.get("from");
  const to = params.get("to");
  if (isDay(from) && isDay(to) && from <= to) return { from, to };
  return PRESETS.find((r) => r === params.get("range")) ?? "24h";
}

export function rangeToParams(params: URLSearchParams, range: DashboardRange): URLSearchParams {
  const next = new URLSearchParams(params);
  for (const key of ["range", "from", "to"]) next.delete(key);
  if (typeof range === "string") next.set("range", range);
  else {
    next.set("from", range.from);
    next.set("to", range.to);
  }
  return next;
}

/** What a panel-data request says about the range. The server ends it now at the latest. */
export function rangeRequest(
  range: DashboardRange,
): { range: TelemetryRange } | { start: string; end: string } {
  if (typeof range === "string") return { range };
  return {
    start: startOfDay(range.from).toISOString(),
    end: startOfDay(addDays(range.to, 1)).toISOString(),
  };
}

/** Whether data up to `end` holds the whole range, so that asking again brings nothing new. */
export function isComplete(range: DashboardRange, end: string | undefined): boolean {
  const asked = rangeRequest(range);
  return end !== undefined && "end" in asked && Date.parse(end) >= Date.parse(asked.end);
}

/** "1 Dec 2026", in the person's language. */
export function formatDay(day: string): string {
  return startOfDay(day).toLocaleDateString(undefined, {
    day: "numeric",
    month: "short",
    year: "numeric",
  });
}

export function formatRange(range: DashboardRange): string {
  if (typeof range === "string") return range;
  return range.from === range.to
    ? formatDay(range.from)
    : `${formatDay(range.from)} – ${formatDay(range.to)}`;
}

/**
 * How long the data these panels show is kept: `days` for the one kept longest (null:
 * forever), and a sentence that names both kinds when they differ.
 */
export function keptFor(
  retention: MetricRetention,
  panels: Panel[],
): { days: number | null; text: string } {
  const sources = new Set(panels.flatMap((p) => p.metrics.map((m) => m.source)));
  const { device_days: device, app_days: app } = retention;
  const both = sources.size !== 1;
  const say = (days: number | null) =>
    days === null ? "without a time limit" : `for ${formatDays(days)}`;
  if (both && device !== app) {
    return {
      days: device === null || app === null ? null : Math.max(device, app),
      text: `Device readings are kept ${say(device)}, app data ${say(app)}.`,
    };
  }
  const days = sources.has("app") ? app : device;
  return { days, text: `Data is kept ${say(days)}.` };
}

/** The server answers at most 3660 days at once. */
const LONGEST_DAYS = 3650;

/** The oldest day that can be chosen: data is still kept, and up to today is one range. */
export function oldestDay(days: number | null): string {
  return addDays(toDay(new Date()), 1 - Math.min(days ?? LONGEST_DAYS, LONGEST_DAYS));
}

export function formatDays(days: number): string {
  if (days % 365 === 0) return days === 365 ? "1 year" : `${days / 365} years`;
  return days === 1 ? "1 day" : `${days} days`;
}
