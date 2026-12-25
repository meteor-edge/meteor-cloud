import { useMemo, type ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { BellPlus, Download } from "lucide-react";
import { Link } from "react-router-dom";

import { getPanelData, type DashboardRange, type Panel, type PanelData } from "@/api/dashboards";
import { ApiError } from "@/api/http";
import { Loading } from "@/components/ui/loading";
import { formatRange, isOver, rangeRequest } from "@/lib/dashboardRange";
import { chartGroups, formatReading, panelCsv, panelTitle } from "@/lib/dashboards";
import { createAlertLink } from "@/lib/telemetry";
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

/** Which devices the panel leaves out, when it does. */
function Coverage({ panel, data }: { panel: Panel; data: PanelData }) {
  const parts: string[] = [];
  if (data.devices_shown < data.devices_reporting) {
    parts.push(
      `Showing ${data.devices_shown} of ${data.devices_reporting} devices${panel.type === "line" ? ". Combine them into one line to cover all." : ""}`,
    );
  } else if (panel.type === "number" && data.devices_reporting > 1) {
    parts.push(`Average of ${data.devices_reporting} devices`);
  } else if (panel.type === "line" && panel.combine && data.devices_reporting > 1) {
    parts.push(`${data.devices_reporting} devices. The band runs from the lowest to the highest.`);
  }
  const silent = data.devices_total - data.devices_reporting;
  if (silent > 0) {
    parts.push(`${silent} ${silent === 1 ? "device" : "devices"} without data in this range`);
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
              {["Time", "Line", "Average", "Lowest", "Highest"].map((head) => (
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
                    <td className="py-1 pr-3">{new Date(p.t).toLocaleString()}</td>
                    <td className="py-1 pr-3">{line.name}</td>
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
    <div key={group.unit}>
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
  deviceId,
  range,
  canCreateAlert = false,
  actions,
}: {
  token: string;
  organizationId: string;
  panel: Panel;
  /** The device chosen on the dashboard, for panels that follow it. */
  deviceId: string | null;
  range: DashboardRange;
  canCreateAlert?: boolean;
  /** Replaces the usual buttons (while editing). */
  actions?: ReactNode;
}) {
  const follows = panel.devices.mode === "dashboard";
  const waiting = follows && !deviceId;
  // Title and width change nothing about the data.
  const shape = { ...panel, title: "", width: 1 };
  const query = useQuery({
    queryKey: ["panel-data", organizationId, token, shape, follows ? deviceId : null, range],
    queryFn: () =>
      getPanelData(token, organizationId, {
        panel,
        device_id: follows ? deviceId : null,
        ...rangeRequest(range),
      }),
    enabled: !waiting,
    refetchInterval: isOver(range) ? false : range === "1h" ? 60_000 : 300_000,
    retry: (count, error) => !(error instanceof ApiError) && count < 1,
  });
  const data = query.data;
  const title = panelTitle(panel, data?.metrics);
  const apps = [...new Set((data?.metrics ?? []).map((m) => m.application_name).filter(Boolean))];
  const first = panel.metrics[0];
  const firstSeries = data?.series.find((s) => s.metric === 0);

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
                    firstSeries && { name: first.name, points: firstSeries.points },
                  )}
                  aria-label={`Create alert for ${title}`}
                  title="Create alert"
                >
                  <BellPlus className="h-4 w-4" aria-hidden />
                </Link>
              )}
              {data && data.devices_reporting > 0 && (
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
        <Message>Choose a device at the top to see this panel.</Message>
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
          <Coverage panel={panel} data={data} />
          {data.series.length > 0 && <DataTable data={data} />}
        </>
      ) : null}
    </section>
  );
}
