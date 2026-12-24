import type { ReactNode } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, ArrowUpCircle, Clock, ExternalLink, RefreshCw } from "lucide-react";
import { Link } from "react-router-dom";

import { listDeviceSoftware, listEndpoints, type DeviceSoftware } from "@/api/fleet";
import { AppActions } from "@/components/apps/AppActions";
import { useDeployedApps } from "@/components/apps/useDeployedApps";
import { osPhaseLabel } from "@/lib/osUpdate";
import { httpsMessage, httpsPending } from "@/components/fleet/httpsStatus";
import { PublicUrlLink } from "@/components/fleet/PublicUrlLink";
import { HealthBadge, StoppedBadge } from "@/components/fleet/StatusBadge";
import { Button } from "@/components/ui/button";
import { deviceLogsHref } from "@/lib/logSources";
import { cn, formatRelativeTime } from "@/lib/utils";

const SYNC_LABELS: Record<string, string> = {
  in_sync: "In sync",
  pending: "Pending",
  updating: "Updating",
  failed: "Failed",
  cancelled: "Cancelled",
  rolled_back: "Rolled back",
  uninstalling: "Uninstalling",
};

function RefreshSoftwareButton({ fetching, onClick }: { fetching: boolean; onClick: () => void }) {
  return (
    <Button
      type="button"
      variant="outline"
      size="sm"
      aria-label="Refresh software"
      disabled={fetching}
      onClick={onClick}
    >
      <RefreshCw className={cn("mr-1 h-3.5 w-3.5", fetching && "animate-spin")} />
      Refresh
    </Button>
  );
}

/** When the workload was last deployed (ISO, sorts as text); the newest Deploy is listed first. */
function deployedAt(row: DeviceSoftware): string {
  return row.desired?.deployed_at ?? row.installed?.deployed_at ?? row.created_at;
}

/** ``2.5.13-1+62fac28a43`` → ``2.5.13-1``: the build part after ``+`` is noise in a list. */
function shortVersion(version: string): string {
  const plus = version.indexOf("+");
  return plus > 0 ? version.slice(0, plus) : version;
}

/** ``2.0`` → ``v2.0``, without doubling a ``v`` the version already has. */
function versionLabel(version: string): string {
  const short = shortVersion(version);
  return /^v\d/.test(short) ? short : `v${short}`;
}

/** One status for the row: the rollout while it is not in sync, else the runtime health. */
function RowStatus({ row, deviceOnline }: { row: DeviceSoftware; deviceOnline: boolean }) {
  const details = [
    row.last_error,
    osPhaseLabel(row.phase),
    row.reported_at ? `Reported ${formatRelativeTime(row.reported_at)}` : null,
  ]
    .filter(Boolean)
    .join("\n");
  let badge: ReactNode;
  if (row.sync_status !== "in_sync") {
    const failed = row.sync_status === "failed" || row.sync_status === "rolled_back";
    badge = (
      <span
        className={cn(
          "inline-flex items-center rounded-full px-2.5 py-0.5 text-xs font-medium",
          failed ? "bg-ember text-midnight" : "bg-muted text-muted-foreground",
        )}
      >
        {SYNC_LABELS[row.sync_status] ?? row.sync_status}
        {row.sync_status === "updating" ? ` (${row.progress_percent}%)` : ""}
      </span>
    );
  } else if (row.stopped_by_user) {
    badge = <StoppedBadge />;
  } else {
    badge = <HealthBadge status={row.health} stale={!deviceOnline} />;
  }
  return (
    <span className="flex min-w-0 items-center gap-1.5" title={details || undefined}>
      {badge}
      {row.last_error && (
        <>
          <AlertTriangle aria-hidden className="h-3.5 w-3.5 shrink-0 text-ember" />
          <span className="min-w-0 truncate text-xs text-ember">{row.last_error}</span>
        </>
      )}
    </span>
  );
}

type DeviceSoftwarePanelProps = {
  token: string;
  organizationId: string;
  deviceId: string;
  canDeploy?: boolean;
  /** When false, health is shown as stale: the last report may no longer be true. */
  deviceOnline?: boolean;
  /** Unhealthy rows get a "View logs" link to this workload's logs on the Access tab. */
  canViewLogs?: boolean;
  /** Title and description, shown on the left of the toolbar. */
  header?: ReactNode;
  /** More toolbar buttons, next to Refresh. */
  actions?: ReactNode;
};

export function DeviceSoftwarePanel({
  token,
  organizationId,
  deviceId,
  canDeploy = false,
  deviceOnline = true,
  canViewLogs = false,
  header,
  actions,
}: DeviceSoftwarePanelProps) {
  const queryClient = useQueryClient();
  const softwareQuery = useQuery({
    queryKey: ["device-software", organizationId, deviceId, token],
    queryFn: () => listDeviceSoftware(token, organizationId, deviceId),
    enabled: Boolean(token && organizationId && deviceId),
  });

  // A failure here only hides the links; the software list still works without them.
  const endpointsQuery = useQuery({
    queryKey: ["endpoints", organizationId, deviceId, token],
    queryFn: () => listEndpoints(token, organizationId, deviceId),
    enabled: Boolean(token && organizationId && deviceId),
    // Like the device page: availability changes on the server while this stays open.
    refetchInterval: 15_000,
  });

  // Run an app containers get Edit and image updates on their row.
  const apps = useDeployedApps(token, organizationId, deviceId, canDeploy);
  const appsRefetch = () =>
    queryClient.invalidateQueries({ queryKey: ["deployed-apps", organizationId] });

  const items = [...(softwareQuery.data ?? [])].sort(
    (a, b) =>
      deployedAt(b).localeCompare(deployedAt(a)) || a.workload_key.localeCompare(b.workload_key),
  );
  const availableEndpoints = (endpointsQuery.data ?? []).filter(
    (endpoint) => endpoint.enabled && endpoint.availability === "ready",
  );
  const deployHref = `/organizations/${organizationId}/deployments?${new URLSearchParams({
    deploy: "1",
    device_id: deviceId,
  }).toString()}`;

  /** The Deploy wizard with the newer version, this device, and the settings of the current Deploy. */
  const updateHref = (row: DeviceSoftware) =>
    `/organizations/${organizationId}/deployments?${new URLSearchParams({
      deploy: "1",
      artifact_id: row.newer!.artifact_id,
      device_id: deviceId,
      ...(row.desired_deployment_id ? { from: row.desired_deployment_id } : {}),
    }).toString()}`;

  const refresh = () =>
    void Promise.all([softwareQuery.refetch(), endpointsQuery.refetch(), appsRefetch()]);

  const toolbar = (
    <div className="flex flex-wrap items-start justify-between gap-3">
      <div className="min-w-0">{header}</div>
      <div className="flex flex-wrap items-center gap-2">
        <RefreshSoftwareButton fetching={softwareQuery.isFetching} onClick={refresh} />
        {actions}
        {canDeploy && items.length > 0 && (
          <Button type="button" size="sm" asChild>
            <Link to={deployHref}>Deploy software</Link>
          </Button>
        )}
      </div>
    </div>
  );

  if (softwareQuery.isLoading) {
    return (
      <div className="space-y-4">
        {header}
        <p className="text-sm text-muted-foreground">Loading software…</p>
      </div>
    );
  }

  if (softwareQuery.isError) {
    return (
      <div className="space-y-4">
        {toolbar}
        <p className="text-sm text-destructive">Could not load software.</p>
      </div>
    );
  }

  if (items.length === 0) {
    return (
      <div className="space-y-4">
        {header}
        {actions && <div className="flex justify-end gap-2">{actions}</div>}
        <div className="rounded-lg border border-dashed border-border bg-card/50 p-6 text-center">
          <p className="text-sm font-medium">No software assigned</p>
          <p className="mt-1 text-sm text-muted-foreground">
            Deploy an artifact to this device to set desired software.
          </p>
          {canDeploy && (
            <Button type="button" className="mt-4" asChild>
              <Link to={deployHref}>Deploy software</Link>
            </Button>
          )}
        </div>
      </div>
    );
  }

  const showActions = canDeploy;

  return (
    <div className="space-y-4">
      {toolbar}
      <div className="overflow-x-auto rounded-md border border-border">
        <table className="w-full min-w-[640px] table-fixed text-left text-sm">
          <thead className="border-b border-border bg-muted/40 text-xs uppercase tracking-wide text-muted-foreground">
            <tr>
              <th className="w-[30%] px-4 py-2.5 font-medium">App</th>
              <th className="w-[18%] px-4 py-2.5 font-medium">Version</th>
              <th className="px-4 py-2.5 font-medium">Status</th>
              <th className="w-[13rem] px-4 py-2.5 text-right font-medium">
                <span className="sr-only">Actions</span>
              </th>
            </tr>
          </thead>
          <tbody>
            {items.map((row) => {
              const endpoints = availableEndpoints.filter(
                (endpoint) =>
                  endpoint.device_software_id === row.id ||
                  endpoint.workload_key === row.workload_key,
              );
              const app = apps.get(row.workload_key);
              const canUpdate = canDeploy && row.newer && row.sync_status !== "uninstalling";
              const running = row.installed ? row.installed.version : row.installed_version;
              const runsOther = Boolean(
                running &&
                row.desired &&
                shortVersion(running) !== shortVersion(row.desired.version),
              );
              const needsLogs = canViewLogs && (row.health === "unhealthy" || row.last_error);
              return (
                <tr key={row.id} className="border-b border-border last:border-0 hover:bg-muted/20">
                  <td className="max-w-0 px-4 py-2.5">
                    <div className="flex min-w-0 items-center gap-2">
                      <Link
                        to={`/organizations/${organizationId}/devices/${deviceId}/software/${row.id}`}
                        className="truncate font-medium text-link hover:underline"
                        title={row.workload_key}
                      >
                        {row.workload_key}
                      </Link>
                      {endpoints.map((endpoint) =>
                        httpsPending(endpoint) ? (
                          <span
                            key={endpoint.id}
                            className="shrink-0 text-muted-foreground"
                            title={httpsMessage(endpoint)}
                          >
                            <Clock aria-hidden className="h-3.5 w-3.5" />
                            <span className="sr-only">{httpsMessage(endpoint)}</span>
                          </span>
                        ) : (
                          <PublicUrlLink
                            key={endpoint.id}
                            endpoint={endpoint}
                            className="shrink-0 text-muted-foreground hover:text-link"
                          >
                            <ExternalLink aria-hidden className="h-3.5 w-3.5" />
                            <span className="sr-only">{endpoint.hostname}</span>
                          </PublicUrlLink>
                        ),
                      )}
                    </div>
                  </td>
                  <td className="max-w-0 px-4 py-2.5">
                    {row.desired ? (
                      <span
                        className="block truncate font-mono text-xs"
                        title={`${row.desired.name} ${row.desired.version}${
                          runsOther ? ` (device runs ${running})` : ""
                        }`}
                      >
                        {versionLabel(row.desired.version)}
                        {runsOther && (
                          <span className="text-muted-foreground">
                            {" "}
                            · runs {versionLabel(running!)}
                          </span>
                        )}
                      </span>
                    ) : running ? (
                      <span className="block truncate font-mono text-xs" title={running}>
                        {versionLabel(running)}
                      </span>
                    ) : (
                      <span className="text-muted-foreground">—</span>
                    )}
                  </td>
                  <td className="max-w-0 px-4 py-2.5">
                    <RowStatus row={row} deviceOnline={deviceOnline} />
                  </td>
                  <td className="whitespace-nowrap px-4 py-2.5">
                    <div className="flex items-center justify-end gap-2">
                      {needsLogs && (
                        <Link
                          to={deviceLogsHref(organizationId, deviceId, {
                            kind: row.kind,
                            workloadKey: row.workload_key,
                          })}
                          className="text-xs text-link hover:underline"
                        >
                          View logs
                        </Link>
                      )}
                      {canUpdate && (
                        <Button type="button" size="sm" asChild>
                          <Link
                            to={updateHref(row)}
                            aria-label={`Update ${row.workload_key} to ${row.newer!.version}`}
                            title={
                              row.newer!.version === row.desired?.version
                                ? `A newer ${row.newer!.version} was pushed`
                                : `Version ${row.newer!.version} is available`
                            }
                          >
                            <ArrowUpCircle className="mr-1 h-3.5 w-3.5" />
                            {row.newer!.version === row.desired?.version
                              ? "Update"
                              : `Update to ${shortVersion(row.newer!.version)}`}
                          </Link>
                        </Button>
                      )}
                      {showActions && app && (
                        <AppActions
                          token={token}
                          organizationId={organizationId}
                          deviceId={deviceId}
                          app={app}
                          offerImageUpdates={!canUpdate}
                        />
                      )}
                    </div>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </div>
  );
}
