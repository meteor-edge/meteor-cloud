import type { Aggregate, DashboardInput, PanelDataScope } from "@/api/dashboards";

/** What a dashboard is looking at. null: still to be chosen. */
export type DashboardScope =
  { mode: "device"; id: string | null } | { mode: "group"; id: string | null } | { mode: "all" };

/** How several devices are shown; null: what suits each metric. */
export type Show = Aggregate | "each" | null;

export const SHOWS: { value: Show; label: string }[] = [
  { value: null, label: "What suits each metric" },
  { value: "average", label: "Average" },
  { value: "highest", label: "Highest" },
  { value: "lowest", label: "Lowest" },
  { value: "total", label: "Total" },
  { value: "each", label: "Each device" },
];

type Defaults = Pick<
  DashboardInput,
  "default_device_id" | "default_device_group_id" | "default_all_devices"
>;

export function defaultScope(dashboard: Defaults | undefined): DashboardScope {
  if (dashboard?.default_all_devices) return { mode: "all" };
  if (dashboard?.default_device_group_id) {
    return { mode: "group", id: dashboard.default_device_group_id };
  }
  return { mode: "device", id: dashboard?.default_device_id ?? null };
}

export function scopeDefaults(scope: DashboardScope): Defaults {
  return {
    default_device_id: scope.mode === "device" ? scope.id : null,
    default_device_group_id: scope.mode === "group" ? scope.id : null,
    default_all_devices: scope.mode === "all",
  };
}

const KEYS = ["device", "group", "all"];

/** The scope in a dashboard's address, or null when it says nothing. An empty id means cleared. */
export function scopeFromParams(params: URLSearchParams): DashboardScope | null {
  if (params.has("all")) return { mode: "all" };
  if (params.has("group")) return { mode: "group", id: params.get("group") || null };
  if (params.has("device")) return { mode: "device", id: params.get("device") || null };
  return null;
}

export function scopeToParams(params: URLSearchParams, scope: DashboardScope): URLSearchParams {
  const next = new URLSearchParams(params);
  for (const key of KEYS) next.delete(key);
  if (scope.mode === "all") next.set("all", "1");
  else next.set(scope.mode, scope.id ?? "");
  return next;
}

export function showFromParams(params: URLSearchParams): Show {
  return SHOWS.find((s) => s.value && s.value === params.get("show"))?.value ?? null;
}

export const isChosen = (scope: DashboardScope) => scope.mode === "all" || scope.id !== null;

/** What a panel-data request says about them. */
export function scopeRequest(scope: DashboardScope, show: Show): PanelDataScope {
  if (scope.mode === "device") return { device_id: scope.id };
  return {
    ...(scope.mode === "group" ? { device_group_id: scope.id } : { all_devices: true }),
    ...(show && { show }),
  };
}
