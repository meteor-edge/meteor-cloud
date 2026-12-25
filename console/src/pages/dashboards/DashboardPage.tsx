import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useParams, useSearchParams } from "react-router-dom";

import { getDashboard } from "@/api/dashboards";
import type { TelemetryRange } from "@/api/fleet/telemetry";
import { useAuth } from "@/auth/AuthContext";
import { PanelView } from "@/components/dashboards/PanelView";
import { DevicePicker } from "@/components/fleet/DevicePicker";
import { RangePicker } from "@/components/fleet/DeviceTelemetryCharts";
import { Loading } from "@/components/ui/loading";
import { RefreshButton } from "@/components/ui/refresh-button";
import { useRefreshAction } from "@/components/ui/use-refresh-action";
import { canEditRules } from "@/lib/permissions";
import { errorText, useOrgRole } from "@/pages/rules/shared";

const RANGES: TelemetryRange[] = ["1h", "6h", "24h", "7d", "30d"];

export function DashboardPage() {
  const { organizationId = "", dashboardId = "" } = useParams();
  const { token } = useAuth();
  const queryClient = useQueryClient();
  const role = useOrgRole(organizationId);
  // Device and range live in the address, so a link shows someone else the same view.
  const [params, setParams] = useSearchParams();
  const dashboard = useQuery({
    queryKey: ["dashboard", organizationId, dashboardId, token],
    queryFn: () => getDashboard(token!, organizationId, dashboardId),
    enabled: Boolean(token && organizationId && dashboardId),
  });
  const { refreshing, refresh } = useRefreshAction(() =>
    queryClient.invalidateQueries({ queryKey: ["panel-data", organizationId] }),
  );
  const setParam = (key: string, value: string) =>
    setParams(
      (current) => {
        const next = new URLSearchParams(current);
        next.set(key, value);
        return next;
      },
      { replace: true },
    );

  const data = dashboard.data;
  const range = RANGES.find((r) => r === params.get("range")) ?? "24h";
  // An empty `device` means cleared on purpose, not "use the default".
  const deviceId = (params.get("device") ?? data?.default_device_id) || null;
  const usesDevice = data?.panels.some((p) => p.devices.mode === "dashboard") ?? false;

  return (
    <section className="mx-auto max-w-6xl space-y-6">
      <div>
        <Link
          className="text-sm text-link hover:underline"
          to={`/organizations/${organizationId}/dashboards`}
        >
          Dashboards
        </Link>
        <div className="mt-1 flex flex-wrap items-center justify-between gap-3">
          <h1 className="min-w-0 truncate text-3xl font-semibold tracking-tight" title={data?.name}>
            {data?.name ?? "Dashboard"}
          </h1>
          <div className="flex items-center gap-2">
            <RefreshButton
              label="Refresh dashboard"
              spinning={refreshing}
              onClick={() => void refresh()}
            />
            <RangePicker value={range} onChange={(value) => setParam("range", value)} />
          </div>
        </div>
      </div>

      {dashboard.isLoading && <Loading label="Loading dashboard…" />}
      {dashboard.isError && (
        <p className="text-sm text-destructive" role="alert">
          {errorText(dashboard.error, "Could not load the dashboard.")}
        </p>
      )}

      {data && token && (
        <>
          {usesDevice && (
            <div className="relative z-10 flex flex-wrap items-start gap-3">
              <span className="pt-1 text-sm text-muted-foreground">Device</span>
              <div className="min-w-0 max-w-md flex-1">
                <DevicePicker
                  token={token}
                  organizationId={organizationId}
                  label="Device shown on this dashboard"
                  single
                  compact
                  value={deviceId ? [deviceId] : []}
                  onChange={(ids) => setParam("device", ids[0] ?? "")}
                />
              </div>
            </div>
          )}
          {data.panels.length === 0 ? (
            <p className="rounded-lg border border-border bg-card p-8 text-center text-sm text-muted-foreground shadow-glow">
              This dashboard has no panels yet.
            </p>
          ) : (
            <div className="grid gap-4 lg:grid-cols-2">
              {data.panels.map((panel) => (
                <PanelView
                  key={panel.id}
                  token={token}
                  organizationId={organizationId}
                  panel={panel}
                  deviceId={deviceId}
                  range={range}
                  canCreateAlert={canEditRules(role)}
                />
              ))}
            </div>
          )}
        </>
      )}
    </section>
  );
}
