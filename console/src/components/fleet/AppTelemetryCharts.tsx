import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ChevronRight } from "lucide-react";
import { Link } from "react-router-dom";

import type { MetricRef } from "@/api/dashboards";
import {
  getDeviceAppStreams,
  getDeviceAppTelemetry,
  type AppStream,
} from "@/api/fleet/appTelemetry";
import type { TelemetryRange } from "@/api/fleet/telemetry";
import { ApiError } from "@/api/http";
import { AddToDashboardDialog } from "@/components/dashboards/AddToDashboardDialog";
import { AppDataDownload } from "@/components/fleet/AppDataDownload";
import { MetricChart, RangePicker } from "@/components/fleet/DeviceTelemetryCharts";
import { Button } from "@/components/ui/button";
import { RefreshButton } from "@/components/ui/refresh-button";
import { useRefreshAction } from "@/components/ui/use-refresh-action";
import { createAlertLink, fieldSpec } from "@/lib/telemetry";
import { cn } from "@/lib/utils";

/** The control plane serves at most this many fields per request. */
const MAX_CHARTS_PER_STREAM = 16;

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

function StreamCharts({
  token,
  organizationId,
  deviceId,
  stream,
  range,
  open,
  onToggle,
  onAdd,
}: {
  token: string;
  organizationId: string;
  deviceId: string;
  stream: AppStream;
  range: TelemetryRange;
  /** A closed stream loads nothing. */
  open: boolean;
  onToggle: () => void;
  onAdd?: (metric: MetricRef) => void;
}) {
  const fields = stream.fields.slice(0, MAX_CHARTS_PER_STREAM);
  const hidden = stream.fields.length - fields.length + stream.more_fields;
  const query = useQuery({
    queryKey: [
      "device-app-telemetry",
      organizationId,
      deviceId,
      stream.application_id,
      stream.stream,
      fields.join(","),
      range,
      token,
    ],
    queryFn: () =>
      getDeviceAppTelemetry(token, organizationId, deviceId, {
        applicationId: stream.application_id,
        stream: stream.stream,
        fields,
        range,
      }),
    enabled: open && fields.length > 0,
    refetchInterval: range === "1h" ? 60_000 : 300_000,
    retry,
  });
  const data = query.data;
  const byName = new Map((data?.series ?? []).map((s) => [s.name, s]));
  // Fields left out of the download (all charted fields are in by default).
  const [excluded, setExcluded] = useState<Set<string>>(new Set());
  const selected = fields.filter((f) => !excluded.has(f));

  function toggle(field: string) {
    setExcluded((current) => {
      const next = new Set(current);
      if (next.has(field)) next.delete(field);
      else next.add(field);
      return next;
    });
  }

  return (
    <section
      className="space-y-3 rounded-xl border border-border bg-field/40 p-4"
      aria-label={`${stream.application_name} · ${stream.stream}`}
    >
      <header className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="min-w-0 text-sm font-semibold text-foreground">
          <button
            type="button"
            className="flex max-w-full items-center gap-1.5 rounded focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
            aria-expanded={open}
            onClick={onToggle}
          >
            <ChevronRight
              className={cn("h-4 w-4 shrink-0 transition-transform", open && "rotate-90")}
              aria-hidden
            />
            <span className="truncate" title={`${stream.application_name} · ${stream.stream}`}>
              {stream.application_name}
              <span className="text-xs font-normal text-muted-foreground"> · {stream.stream}</span>
            </span>
          </button>
        </h3>
        <div className="flex flex-wrap items-center gap-3">
          <span className="text-xs text-muted-foreground">
            Last data {new Date(stream.last_seen).toLocaleString()}
          </span>
          {open && fields.length > 0 ? (
            <AppDataDownload
              token={token}
              organizationId={organizationId}
              deviceId={deviceId}
              stream={stream}
              fields={selected}
              range={range}
            />
          ) : null}
        </div>
      </header>
      {!open ? null : fields.length === 0 ? (
        <p className="text-sm text-muted-foreground">This stream has no numeric fields to chart.</p>
      ) : query.isLoading ? (
        <p className="text-sm text-muted-foreground">Loading…</p>
      ) : query.isError ? (
        <p className="text-sm text-muted-foreground">{errorText(query.error)}</p>
      ) : data ? (
        <div className="grid gap-3 lg:grid-cols-2">
          {fields.map((field) => {
            const series = byName.get(field) ?? { name: field, points: [] };
            return (
              <div key={field} className="space-y-1">
                <MetricChart
                  spec={fieldSpec(field, series)}
                  series={series}
                  start={data.start}
                  end={data.end}
                  bucketSeconds={data.bucket_seconds}
                  range={range}
                />
                <div className="flex flex-wrap items-center gap-4">
                  <Link
                    to={createAlertLink(organizationId, stream, field, series)}
                    className="text-xs text-meteor-cyan hover:underline"
                    aria-label={`Create alert on ${stream.stream} ${field}`}
                  >
                    Create alert
                  </Link>
                  {onAdd && (
                    <button
                      type="button"
                      className="text-xs text-meteor-cyan hover:underline"
                      aria-label={`Add ${stream.stream} ${field} to a dashboard`}
                      onClick={() =>
                        onAdd({
                          source: "app",
                          application_id: stream.application_id,
                          stream: stream.stream,
                          name: field,
                        })
                      }
                    >
                      Add to dashboard
                    </button>
                  )}
                  <label className="flex items-center gap-1 text-xs text-muted-foreground">
                    <input
                      type="checkbox"
                      checked={!excluded.has(field)}
                      onChange={() => toggle(field)}
                      aria-label={`Include ${field} in the download`}
                    />
                    In download
                  </label>
                </div>
              </div>
            );
          })}
        </div>
      ) : null}
      {open && hidden > 0 ? (
        <p className="text-xs text-muted-foreground">
          {hidden} more field{hidden === 1 ? "" : "s"} not shown. Charts show the {fields.length}{" "}
          most recently sent.
        </p>
      ) : null}
    </section>
  );
}

/** Charts of the numbers that applications on the device publish to their own streams. */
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
  // Kept here so that a new range or a refresh leaves open what the person opened.
  const [opened, setOpened] = useState<Record<string, boolean>>({});
  const [adding, setAdding] = useState<MetricRef | null>(null);
  const [range, setRange] = useState<TelemetryRange>("24h");
  const query = useQuery({
    queryKey: ["device-app-streams", organizationId, deviceId, range, token],
    queryFn: () => getDeviceAppStreams(token, organizationId, deviceId, range),
    refetchInterval: 300_000,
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
  const data = query.data;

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
          {canManageDashboards && data && data.streams.length > 0 && (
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
        <p className="text-sm text-muted-foreground">Loading app data…</p>
      ) : query.isError ? (
        <p className="text-sm text-muted-foreground">{errorText(query.error)}</p>
      ) : data && data.streams.length === 0 ? (
        <div className="space-y-1 text-sm text-muted-foreground">
          <p>No app data in this range.</p>
          <p>
            Apps deployed to this device can publish numbers with the SDK, for example{" "}
            <code className="text-xs">
              client.publish("energy.metrics", {"{"}"soc_percent": 87{"}"})
            </code>
            . Each numeric field gets a chart here.
          </p>
        </div>
      ) : data ? (
        <div className="space-y-4">
          {data.streams.map((stream, index) => {
            const key = `${stream.application_id}/${stream.stream}`;
            const open = opened[key] ?? index === 0;
            return (
              <StreamCharts
                key={key}
                token={token}
                organizationId={organizationId}
                deviceId={deviceId}
                stream={stream}
                range={range}
                open={open}
                onToggle={() => setOpened((current) => ({ ...current, [key]: !open }))}
                onAdd={canManageDashboards ? setAdding : undefined}
              />
            );
          })}
          {data.more_streams > 0 ? (
            <p className="text-xs text-muted-foreground">
              {data.more_streams} older stream{data.more_streams === 1 ? "" : "s"} not shown.
            </p>
          ) : null}
        </div>
      ) : null}
      {adding && (
        <AddToDashboardDialog
          token={token}
          organizationId={organizationId}
          deviceId={deviceId}
          metric={adding}
          label={adding.name}
          onClose={() => setAdding(null)}
        />
      )}
    </div>
  );
}
