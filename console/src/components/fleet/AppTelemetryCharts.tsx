import { useId, useMemo, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ChevronRight, Search } from "lucide-react";
import { Link } from "react-router-dom";

import type { MetricRef } from "@/api/dashboards";
import { getDeviceAppStreams, getDeviceAppTelemetry } from "@/api/fleet/appTelemetry";
import type { TelemetryRange } from "@/api/fleet/telemetry";
import { ApiError } from "@/api/http";
import { AddToDashboardDialog } from "@/components/dashboards/AddToDashboardDialog";
import { AppDataDownload } from "@/components/fleet/AppDataDownload";
import { MetricChart, RangePicker } from "@/components/fleet/DeviceTelemetryCharts";
import { Button } from "@/components/ui/button";
import { Loading } from "@/components/ui/loading";
import { RefreshButton } from "@/components/ui/refresh-button";
import { useRefreshAction } from "@/components/ui/use-refresh-action";
import { appGroups, searchGroups, type AppGroup, type AppMetricRow } from "@/lib/appMetrics";
import { createAlertLink, fieldSpec } from "@/lib/telemetry";
import { cn, formatRelativeTime } from "@/lib/utils";
import { formatNumber } from "@/pages/rules/shared";

// A refused or unconfigured request will not get better by retrying.
const retry = (count: number, error: unknown) => !(error instanceof ApiError) && count < 1;

function errorText(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.code === "telemetry_unavailable") {
      return "App data charts are not enabled on this installation. They need the data API with ClickHouse.";
    }
    return error.message;
  }
  return "App data is unavailable right now.";
}

type Refused = { refused: ApiError };

/** A "no" of the server is an answer too: it takes the place of the data from before. */
async function orRefused<T extends object>(answer: Promise<T>): Promise<T | Refused> {
  try {
    return await answer;
  } catch (error) {
    if (error instanceof ApiError && [401, 403, 404].includes(error.status)) {
      return { refused: error };
    }
    throw error;
  }
}

function read<T extends object>(query: { data: T | Refused | undefined; error: unknown }) {
  const { data, error } = query;
  return data && "refused" in data
    ? { data: undefined, error: data.refused }
    : { data: data as T | undefined, error };
}

const exactTime = (iso: string | null) => (iso ? new Date(iso).toLocaleString() : undefined);

/** What is on screen stays there when a refresh fails, but says so. */
function RefreshProblem({ error }: { error: unknown }) {
  return (
    <p role="alert" className="text-sm text-destructive">
      Could not refresh, so these values may be old. {errorText(error)}
    </p>
  );
}

/** The chart of an opened metric, and what to do with it. */
function MetricDetail({
  token,
  organizationId,
  deviceId,
  row,
  range,
  onAdd,
}: {
  token: string;
  organizationId: string;
  deviceId: string;
  row: AppMetricRow;
  range: TelemetryRange;
  onAdd?: () => void;
}) {
  const { stream, name } = row;
  const query = useQuery({
    queryKey: [
      "device-app-telemetry",
      organizationId,
      deviceId,
      stream.application_id,
      stream.stream,
      name,
      range,
      token,
    ],
    queryFn: () =>
      orRefused(
        getDeviceAppTelemetry(token, organizationId, deviceId, {
          applicationId: stream.application_id,
          stream: stream.stream,
          fields: [name],
          range,
        }),
      ),
    refetchInterval: 60_000, // like the list, so that both tell the same
    retry,
  });
  if (query.isLoading) return <Loading size="sm" />;
  const { data, error } = read(query);
  if (!data) return <p className="text-sm text-muted-foreground">{errorText(error)}</p>;
  const series = data.series.find((s) => s.name === name) ?? { name, points: [] };
  // A unit such as kW stands apart from the number, % and °C do not.
  const unit = /^[a-z]/i.test(row.unit) ? ` ${row.unit}` : row.unit;
  return (
    <div className="space-y-2">
      {query.isError && <RefreshProblem error={query.error} />}
      <MetricChart
        spec={{ ...fieldSpec(name, series), label: row.label, unit }}
        series={series}
        start={data.start}
        end={data.end}
        bucketSeconds={data.bucket_seconds}
        range={range}
        current={row.value !== null && row.at ? { value: row.value, at: row.at } : null}
      />
      <div className="flex flex-wrap items-center gap-2">
        <Button asChild size="sm" variant="secondary">
          <Link to={createAlertLink(organizationId, stream, name, series, { device: [deviceId] })}>
            Create alert
          </Link>
        </Button>
        {onAdd && (
          <Button type="button" size="sm" variant="secondary" onClick={onAdd}>
            Add to dashboard
          </Button>
        )}
        <span
          className="min-w-0 truncate text-xs text-muted-foreground"
          title={`${stream.stream} · ${name}`}
        >
          Sent as <code>{name}</code> on <code>{stream.stream}</code>
        </span>
      </div>
    </div>
  );
}

function MetricRow({
  row,
  open,
  onToggle,
  children,
}: {
  row: AppMetricRow;
  open: boolean;
  onToggle: () => void;
  children: React.ReactNode;
}) {
  const id = useId();
  return (
    <li>
      <button
        type="button"
        aria-expanded={open}
        aria-controls={open ? id : undefined}
        onClick={onToggle}
        className="flex w-full items-center gap-3 px-3 py-2.5 text-left text-sm transition-colors hover:bg-[var(--tab-hover)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring"
      >
        <ChevronRight
          className={cn(
            "h-4 w-4 shrink-0 text-muted-foreground transition-transform",
            open && "rotate-90",
          )}
          aria-hidden
        />
        <span className="min-w-0 flex-1 truncate" title={`${row.stream.stream} · ${row.name}`}>
          <span className="font-medium text-foreground">{row.label}</span>
          {row.note && (
            <>
              {" "}
              <span className="text-xs text-muted-foreground">· {row.note}</span>
            </>
          )}
        </span>{" "}
        <span className="shrink-0 font-semibold tabular-nums text-foreground">
          {row.value === null ? "—" : formatNumber(row.value, row.unit)}
        </span>
        <span
          className="hidden w-24 shrink-0 text-right text-xs text-muted-foreground sm:block"
          title={exactTime(row.at)}
        >
          {formatRelativeTime(row.at)}
        </span>
      </button>
      {open && (
        <div id={id} className="px-3 pb-4 pt-1 sm:pl-10">
          {children}
        </div>
      )}
    </li>
  );
}

/** Every number that applications on the device publish: one searchable list, by app. */
export function AppTelemetryCharts({
  token,
  organizationId,
  deviceId,
  canManageDashboards = false,
}: {
  token: string;
  organizationId: string;
  deviceId: string;
  canManageDashboards?: boolean;
}) {
  // Kept here so that a new range, a search or a refresh leaves open what the person opened.
  const [opened, setOpened] = useState<Record<string, boolean>>({});
  const [adding, setAdding] = useState<{ metric: MetricRef; label: string } | null>(null);
  const [range, setRange] = useState<TelemetryRange>("24h");
  const [search, setSearch] = useState("");
  const query = useQuery({
    queryKey: ["device-app-streams", organizationId, deviceId, range, token],
    queryFn: () => orRefused(getDeviceAppStreams(token, organizationId, deviceId, range)),
    // The list carries the newest values.
    refetchInterval: 60_000,
    placeholderData: (previous) => previous,
    retry,
  });
  const queryClient = useQueryClient();
  const { refreshing, refresh } = useRefreshAction(() =>
    Promise.all([
      query.refetch(),
      queryClient.invalidateQueries({
        queryKey: ["device-app-telemetry", organizationId, deviceId],
      }),
    ]),
  );
  const { data, error } = read(query);
  const groups = useMemo(() => appGroups(data?.streams ?? []), [data]);
  const shown = useMemo(() => searchGroups(groups, search), [groups, search]);
  const matching = new Map(shown.map((group) => [group.id, group.rows]));
  const count = (list: AppGroup[]) => list.reduce((n, group) => n + group.rows.length, 0);
  const total = count(groups);
  const found = count(shown);
  const unlisted = groups.reduce((n, group) => n + group.more, 0);

  function add(row: AppMetricRow) {
    setAdding({
      metric: {
        source: "app",
        application_id: row.stream.application_id,
        stream: row.stream.stream,
        name: row.name,
      },
      label: row.label,
    });
  }

  return (
    <div className="space-y-4 rounded-lg border border-border bg-card p-4 shadow-glow sm:p-5">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <p className="text-[11px] font-semibold uppercase tracking-[0.14em] text-meteor-cyan">
            Data
          </p>
          <h2 className="mt-1 text-base font-semibold text-foreground">What apps on it report</h2>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {canManageDashboards && groups.length > 0 && (
            <Button asChild size="sm" variant="secondary">
              <Link to={`/organizations/${organizationId}/dashboards?new=1&device=${deviceId}`}>
                Create dashboard from this device
              </Link>
            </Button>
          )}
          <RefreshButton
            label="Refresh app data"
            spinning={refreshing}
            onClick={() => void refresh()}
          />
          <RangePicker value={range} onChange={setRange} />
        </div>
      </div>

      {query.isLoading ? (
        <Loading size="sm" label="Loading app data…" />
      ) : !data ? (
        <p className="text-sm text-muted-foreground">{errorText(error)}</p>
      ) : groups.length === 0 ? (
        <div className="space-y-1 text-sm text-muted-foreground">
          {query.isError && <RefreshProblem error={query.error} />}
          <p>No app data in this range.</p>
          <p>
            Apps deployed to this device can publish numbers with the SDK, for example{" "}
            <code className="text-xs">
              client.publish("energy.metrics", {"{"}"soc_percent": 87{"}"})
            </code>
            . Each numeric field gets a chart here.
          </p>
        </div>
      ) : (
        <div className="space-y-5">
          {query.isError && <RefreshProblem error={query.error} />}
          <div className="flex items-center gap-3">
            <div className="relative min-w-0 flex-1">
              <Search
                className="pointer-events-none absolute left-3 top-1/2 z-10 h-4 w-4 -translate-y-1/2 text-muted-foreground"
                aria-hidden
              />
              <input
                type="search"
                aria-label="Find a metric"
                placeholder="Find a metric or an app, for example power"
                value={search}
                onChange={(event) => setSearch(event.target.value)}
                className="h-9 w-full rounded-md border border-input bg-field pl-9 pr-3 text-sm placeholder:text-muted-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
              />
            </div>
            <p role="status" className="shrink-0 text-xs tabular-nums text-muted-foreground">
              {search.trim() ? `${found} of ${total}` : total} metric{total === 1 ? "" : "s"}
            </p>
          </div>

          {shown.length === 0 && (
            <p className="text-sm text-muted-foreground">
              No metric matches “{search.trim()}” in the last {range}.
              {unlisted > 0 &&
                ` ${unlisted} metric${unlisted === 1 ? " that was" : "s that were"} sent less recently ${unlisted === 1 ? "is" : "are"} not listed, so not searched.`}
              {data.more_streams > 0 && " Older streams are not searched."}
            </p>
          )}
          {/* Hidden, not gone: a download that runs keeps its place to say what went wrong. */}
          {groups.map((group) => (
            <section
              key={group.id}
              aria-label={group.name}
              className="space-y-2"
              hidden={!matching.has(group.id)}
            >
              <header className="flex items-center justify-between gap-3">
                <h3 className="flex min-w-0 items-baseline gap-2 text-sm font-semibold text-foreground">
                  <span className="truncate" title={group.name}>
                    {group.name}
                  </span>
                  <span
                    className="shrink-0 text-xs font-normal text-muted-foreground"
                    title={exactTime(group.lastSeen)}
                  >
                    {group.removed ? "Removed app · " : ""}
                    {formatRelativeTime(group.lastSeen)}
                  </span>
                </h3>
                <AppDataDownload
                  token={token}
                  organizationId={organizationId}
                  deviceId={deviceId}
                  appName={group.name}
                  streams={group.streams}
                  range={range}
                />
              </header>
              <ul className="divide-y divide-border rounded-xl border border-border bg-field/40">
                {(matching.get(group.id) ?? []).map((row) => (
                  <MetricRow
                    key={row.key}
                    row={row}
                    open={Boolean(opened[row.key])}
                    onToggle={() =>
                      setOpened((current) => ({ ...current, [row.key]: !current[row.key] }))
                    }
                  >
                    <MetricDetail
                      token={token}
                      organizationId={organizationId}
                      deviceId={deviceId}
                      row={row}
                      range={range}
                      onAdd={canManageDashboards ? () => add(row) : undefined}
                    />
                  </MetricRow>
                ))}
              </ul>
              {group.more > 0 && (
                <p className="text-xs text-muted-foreground">
                  {group.more} more metric{group.more === 1 ? "" : "s"} not listed: only the most
                  recently sent are.
                </p>
              )}
            </section>
          ))}
          {data.more_streams > 0 ? (
            <p className="text-xs text-muted-foreground">
              {data.more_streams} older stream{data.more_streams === 1 ? "" : "s"} not shown.
            </p>
          ) : null}
        </div>
      )}
      {adding && (
        <AddToDashboardDialog
          token={token}
          organizationId={organizationId}
          deviceId={deviceId}
          metric={adding.metric}
          label={adding.label}
          onClose={() => setAdding(null)}
        />
      )}
    </div>
  );
}
