import { useMemo, type ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { BellPlus, Download } from "lucide-react";
import { Link } from "react-router-dom";

import {
  getPanelData,
  type DashboardRange,
  type Panel,
  type PanelData,
  type PanelMetric,
} from "@/api/dashboards";
import { ApiError } from "@/api/http";
import { Loading } from "@/components/ui/loading";
import { formatRange, isComplete, rangeRequest } from "@/lib/dashboardRange";
import {
  chartGroups,
  combinedName,
  formatReading,
  MAX_PANEL_DEVICES,
  panelCsv,
  panelTitle,
} from "@/lib/dashboards";
import { isChosen, scopeRequest, type DashboardScope, type Show } from "@/lib/dashboardScope";
import { createAlertLink, type AlertDevices } from "@/lib/telemetry";
import { cn, formatRelativeTime } from "@/lib/utils";

import { LineChart } from "./LineChart";

const iconClass =
  "inline-flex h-7 w-7 items-center justify-center rounded-md text-muted-foreground hover:bg-secondary hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring";

function saveCsv(data: PanelData, title: string, range: DashboardRange) {
  const url = URL.createObjectURL(new Blob([panelCsv(data)], { type: "text/csv;charset=utf-8" }));
  const link = document.createElement("a");
  link.href = url;
  link.download = `${
    title
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, "-")
      .replace(/^-+|-+$/g, "") || "panel"
  }-${typeof range === "string" ? range : `${range.from}-to-${range.to}`}.csv`;
  link.click();
  URL.revokeObjectURL(url);
}

function Message({ children }: { children: ReactNode }) {
  return (
    <p className="flex min-h-40 items-center justify-center px-4 text-center text-sm text-muted-foreground">
      {children}
    </p>
  );
}

/** The two ends of a group: where to look next. */
function Extremes({
  metric,
  linkTo,
}: {
  metric: PanelMetric;
  linkTo: ((deviceId: string) => string) | null;
}) {
  // Nobody stands out when all have the same value.
  if (!metric.highest || !metric.lowest || metric.highest.value === metric.lowest.value) {
    return null;
  }
  return (
    <p className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted-foreground">
      {[
        { label: "Highest", device: metric.highest },
        { label: "Lowest", device: metric.lowest },
      ].map(({ label, device }) => (
        <span key={label} className="inline-flex min-w-0 max-w-full gap-1">
          {label}
          {linkTo ? (
            <Link
              className="min-w-0 truncate text-link hover:underline"
              to={linkTo(device.device_id)}
              title={device.device_name}
            >
              {device.device_name}
            </Link>
          ) : (
            <span className="min-w-0 truncate" title={device.device_name}>
              {device.device_name}
            </span>
          )}
          <span className="shrink-0 tabular-nums text-foreground">
            {formatReading(device.value, metric.unit)}
          </span>
        </span>
      ))}
    </p>
  );
}

/** An alert from a panel watches the devices the panel shows. */
function alertDevices({ devices }: Panel, scope: DashboardScope): AlertDevices {
  if (devices.mode === "devices") return { device: devices.device_ids };
  if (devices.mode === "group") return { group: devices.device_group_id ?? undefined };
  if (devices.mode === "all" || scope.mode === "all") return { all: true };
  if (scope.mode === "group") return { group: scope.id ?? undefined };
  return { device: scope.id ? [scope.id] : [] };
}

/** The numbers an alert on this panel compares: each device's, or their average or total. */
function alertPoints(data: PanelData | undefined) {
  const series = data?.series.find((s) => s.metric === 0);
  const { aggregate, highest } = data?.metrics[0] ?? {};
  // Its lowest and highest are those of single devices.
  if (aggregate === "average") return series?.points.map((p) => ({ ...p, min: p.avg, max: p.avg }));
  if (!series || !highest || aggregate !== "lowest") {
    return series?.points;
  }
  const { value } = highest;
  return [{ ...series.points[0], avg: value, min: value, max: value }];
}

/** How devices were combined, and which the panel leaves out. */
function Coverage({ panel, data }: { panel: Panel; data: PanelData }) {
  const parts: string[] = [];
  const combined = data.metrics.filter((m) => m.aggregate);
  const same = new Set(combined.map((m) => m.aggregate)).size === 1;
  if (data.devices_shown < data.devices_reporting) {
    parts.push(
      `Showing ${data.devices_shown} of ${data.devices_reporting} devices${panel.type === "line" ? `, the ${panel.sort} ones` : ""}`,
    );
  } else if (combined.length > 0) {
    // Panels with several metrics name each line instead.
    if (same) {
      const alike = new Set(combined.map((m) => m.devices)).size === 1;
      parts.push(
        ...(alike
          ? [combinedName(combined[0])]
          : combined.map((m) => `${m.label}: ${combinedName(m)}`)),
      );
    }
    if (panel.type === "line" && data.series.length === 1 && combined[0].aggregate === "average") {
      parts.push("The band runs from the lowest to the highest");
    }
  }
  const asked = Math.min(data.devices_total, MAX_PANEL_DEVICES);
  const silent = asked - data.devices_reporting;
  if (silent > 0) {
    parts.push(`${silent} ${silent === 1 ? "device" : "devices"} without data in this range`);
  }
  if (data.devices_total > asked) {
    parts.push(`${data.devices_total - asked} more left out: a panel covers ${asked} at most`);
  }
  return parts.length ? (
    <p className="mt-2 text-xs text-muted-foreground">{parts.join(" · ")}</p>
  ) : null;
}

function DataTable({ data }: { data: PanelData }) {
  return (
    <details className="mt-2 text-xs text-muted-foreground">
      <summary className="cursor-pointer select-none">Show data</summary>
      <div className="mt-2 max-h-48 overflow-auto">
        <table className="w-full text-left tabular-nums">
          <thead>
            <tr>
              {["Time", "Line", "Value", "Lowest", "Highest"].map((head) => (
                <th key={head} className="py-1 pr-3 font-medium">
                  {head}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {chartGroups(data).flatMap((group) =>
              group.lines.flatMap((line) =>
                [...line.points].reverse().map((p) => (
                  <tr key={`${line.key}:${p.t}`} className="border-t border-border">
                    <td className="whitespace-nowrap py-1 pr-3">
                      {new Date(p.t).toLocaleString()}
                    </td>
                    <td className="max-w-40 truncate py-1 pr-3" title={line.name}>
                      {line.name}
                    </td>
                    <td className="py-1 pr-3 text-foreground">
                      {formatReading(p.avg, group.unit)}
                    </td>
                    <td className="py-1 pr-3">{formatReading(p.min, group.unit)}</td>
                    <td className="py-1">{formatReading(p.max, group.unit)}</td>
                  </tr>
                )),
              ),
            )}
          </tbody>
        </table>
      </div>
    </details>
  );
}

function PanelBody({
  data,
  range,
  panel,
  organizationId,
}: {
  data: PanelData;
  range: DashboardRange;
  panel: Panel;
  organizationId: string;
}) {
  const groups = useMemo(() => chartGroups(data), [data]);
  const period = typeof range === "string" ? `the last ${range}` : formatRange(range);
  const nothing = (
    <Message>
      {typeof range === "string"
        ? `Nothing was reported in ${period}. Try a longer range.`
        : `There is no data for ${period}.`}
    </Message>
  );
  if (data.devices_total === 0) {
    return <Message>No devices to show here.</Message>;
  }
  if (data.devices_reporting === 0) {
    return nothing;
  }
  if (panel.type === "table") {
    return (
      <div className="max-h-[19rem] overflow-auto">
        <table className="w-full table-fixed text-left text-sm">
          <thead className="text-xs text-muted-foreground">
            <tr>
              <th className="py-1.5 font-medium">Device</th>
              {data.metrics.map((metric, i) => (
                <th
                  key={i}
                  className="truncate py-1.5 pl-3 text-right font-medium"
                  title={metric.label}
                >
                  {metric.label}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {data.rows.map((row) => (
              <tr key={row.device_id} className="border-t border-border">
                <td className="truncate py-1.5" title={row.device_name}>
                  <Link
                    className="hover:underline"
                    to={`/organizations/${organizationId}/devices/${row.device_id}`}
                  >
                    {row.device_name}
                  </Link>
                </td>
                {row.values.map((value, i) => (
                  <td
                    key={i}
                    className="py-1.5 pl-3 text-right tabular-nums"
                    title={
                      value ? `Reported ${formatRelativeTime(value.at)}` : "No data in this range"
                    }
                  >
                    {value ? formatReading(value.value, data.metrics[i].unit) : "–"}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    );
  }
  const charts = groups.map((group) => (
    <div key={group.lines[0].key}>
      {groups.length > 1 && (
        <p className="mb-2 truncate text-xs text-muted-foreground" title={group.label}>
          {group.label}
        </p>
      )}
      <LineChart
        group={group}
        start={data.start}
        end={data.end}
        bucketSeconds={data.bucket_seconds}
        period={period}
      />
    </div>
  ));
  if (panel.type === "number") {
    return (
      <div className="space-y-4">
        {data.value && (
          <p>
            <span className="text-4xl font-semibold tracking-tight">
              {formatReading(data.value.value, data.metrics[0].unit)}
            </span>{" "}
            <span className="text-xs text-muted-foreground">
              {formatRelativeTime(data.value.at)}
            </span>
          </p>
        )}
        {/* One reading a day (disk use) is no trend. */}
        {data.series.some((s) => s.points.length > 1) && charts}
      </div>
    );
  }
  return charts.length ? <div className="space-y-5">{charts}</div> : nothing;
}

/** One panel: loads its own data, so a slow or broken panel never holds up the others. */
export function PanelView({
  token,
  organizationId,
  panel,
  scope,
  show = null,
  deviceLink,
  range,
  canCreateAlert = false,
  actions,
}: {
  token: string;
  organizationId: string;
  panel: Panel;
  /** What is chosen on the dashboard, for panels that follow it. */
  scope: DashboardScope;
  show?: Show;
  /** Where the highest and lowest device lead. Default: their pages. null: nowhere, while editing. */
  deviceLink?: ((deviceId: string) => string) | null;
  range: DashboardRange;
  canCreateAlert?: boolean;
  /** Replaces the usual buttons (while editing). */
  actions?: ReactNode;
}) {
  const follows = panel.devices.mode === "dashboard";
  const waiting = follows && !isChosen(scope);
  const chosen = follows ? scopeRequest(scope, show) : {};
  // Title and width change nothing about the data.
  const shape = { ...panel, title: "", width: 1 };
  const query = useQuery({
    queryKey: ["panel-data", organizationId, token, shape, chosen, range],
    queryFn: () =>
      getPanelData(token, organizationId, {
        panel,
        ...chosen,
        ...rangeRequest(range),
      }),
    enabled: !waiting,
    refetchInterval: ({ state }) =>
      isComplete(range, state.data?.end) ? false : range === "1h" ? 60_000 : 300_000,
    retry: (count, error) => !(error instanceof ApiError) && count < 1,
  });
  const data = query.data;
  const title = panelTitle(panel, data?.metrics);
  const apps = [...new Set((data?.metrics ?? []).map((m) => m.application_name).filter(Boolean))];
  const first = panel.metrics[0];
  const usual = alertPoints(data);
  const combined = data?.metrics[0]?.aggregate;

  return (
    <section
      aria-label={title}
      className={cn(
        "min-w-0 rounded-lg border border-border bg-card p-4 shadow-glow",
        panel.width === 2 && "lg:col-span-2",
      )}
    >
      <header className="mb-3 flex items-start justify-between gap-2">
        <div className="min-w-0">
          <h2 className="truncate text-sm font-semibold" title={title}>
            {title}
          </h2>
          {apps.length > 0 && (
            <p className="truncate text-xs text-muted-foreground" title={apps.join(", ")}>
              {apps.join(", ")}
            </p>
          )}
        </div>
        <div className="flex shrink-0 items-center">
          {actions ?? (
            <>
              {canCreateAlert && (
                <Link
                  className={iconClass}
                  to={createAlertLink(
                    organizationId,
                    first.application_id
                      ? { application_id: first.application_id, stream: first.stream }
                      : null,
                    first.name,
                    usual && { name: first.name, points: usual },
                    {
                      ...alertDevices(panel, scope),
                      ...((combined === "average" || combined === "total") && {
                        combine: combined,
                      }),
                    },
                  )}
                  aria-label={`Create alert for ${title}`}
                  title="Create alert"
                >
                  <BellPlus className="h-4 w-4" aria-hidden />
                </Link>
              )}
              {data && !query.isError && data.devices_reporting > 0 && (
                <button
                  type="button"
                  className={iconClass}
                  onClick={() => saveCsv(data, title, range)}
                  aria-label={`Download ${title} as CSV`}
                  title="Download what is shown as CSV"
                >
                  <Download className="h-4 w-4" aria-hidden />
                </button>
              )}
            </>
          )}
        </div>
      </header>
      {waiting ? (
        <Message>Choose a device or a group at the top to see this panel.</Message>
      ) : query.isLoading ? (
        <Loading size="sm" className="min-h-40 justify-center" />
      ) : query.isError ? (
        <Message>
          {query.error instanceof ApiError
            ? query.error.message
            : "This panel could not be loaded. Check your connection."}
        </Message>
      ) : data ? (
        <>
          <PanelBody data={data} range={range} panel={panel} organizationId={organizationId} />
          {panel.type !== "table" && data.metrics.length === 1 && (
            <Extremes
              metric={data.metrics[0]}
              linkTo={
                deviceLink === null
                  ? null
                  : (follows && deviceLink) ||
                    ((id) => `/organizations/${organizationId}/devices/${id}`)
              }
            />
          )}
          <Coverage panel={panel} data={data} />
          {data.series.length > 0 && <DataTable data={data} />}
        </>
      ) : null}
    </section>
  );
}
