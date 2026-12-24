import type { ReactNode } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowUpCircle, ExternalLink, RefreshCw, Rocket } from "lucide-react";
import { Link } from "react-router-dom";

import { listDeviceSoftware, listEndpoints, type DeviceSoftware } from "@/api/fleet";
import { AppActions } from "@/components/apps/AppActions";
import { useDeployedApps } from "@/components/apps/useDeployedApps";
import { osPhaseLabel } from "@/lib/osUpdate";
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

/** The Deploy a workload came from: its page has Rollback, Uninstall and Deploy again. */
function DeployLink({
  organizationId,
  summary,
  workload,
}: {
  organizationId: string;
  summary: NonNullable<DeviceSoftware["desired"]>;
  workload: string;
}) {
  return (
    <Link
      to={`/organizations/${organizationId}/deployments/${summary.deployment_id}`}
      aria-label={`Deploy of ${workload}: ${summary.deployment_name || `${summary.name} ${summary.version}`}`}
      title="Open this Deploy to roll back, uninstall or deploy again"
      className="mt-1 flex items-center gap-1 text-xs text-link hover:underline"
    >
      <Rocket className="h-3 w-3 shrink-0" />
      <span className="truncate">{summary.deployment_name || "Deploy"}</span>
    </Link>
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
        <table className="w-full min-w-[720px] text-left text-sm">
          <thead className="border-b border-border bg-muted/40 text-xs uppercase tracking-wide text-muted-foreground">
            <tr>
              <th className="px-4 py-2.5 font-medium">Workload</th>
              <th className="px-4 py-2.5 font-medium">Version</th>
              <th className="px-4 py-2.5 font-medium">Sync</th>
              <th className="px-4 py-2.5 font-medium">Health</th>
              {showActions && (
                <th className="px-4 py-2.5 text-right font-medium">
                  <span className="sr-only">Actions</span>
                </th>
              )}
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
              const installedDiffers =
                row.installed && row.installed.deployment_id !== row.desired?.deployment_id;
              return (
                <tr key={row.id} className="border-b border-border align-top last:border-0">
                  <td className="max-w-[18rem] px-4 py-3">
                    <Link
                      to={`/organizations/${organizationId}/devices/${deviceId}/software/${row.id}`}
                      className="font-medium text-link hover:underline"
                    >
                      {row.workload_key}
                    </Link>
                    {endpoints.map((endpoint) => (
                      <div key={endpoint.id} className="mt-1 text-xs text-muted-foreground">
                        <PublicUrlLink
                          endpoint={endpoint}
                          className="flex items-center gap-1 hover:text-link hover:underline"
                        >
                          <ExternalLink className="h-3 w-3 shrink-0" />
                          <span className="truncate">{endpoint.hostname}</span>
                        </PublicUrlLink>
                      </div>
                    ))}
                  </td>
                  <td className="max-w-[14rem] px-4 py-3">
                    {row.desired ? (
                      <span
                        className="rounded-full border border-border px-2 py-0.5 font-mono text-xs"
                        title={`${row.desired.name} version ${row.desired.version}`}
                      >
                        v{row.desired.version}
                      </span>
                    ) : (
                      <span className="text-muted-foreground">—</span>
                    )}
                    {installedDiffers || (!row.installed && row.installed_version) ? (
                      <p className="mt-1 text-xs text-muted-foreground">
                        running{" "}
                        <span className="font-mono">
                          {row.installed ? row.installed.version : row.installed_version}
                        </span>
                      </p>
                    ) : null}
                    {row.desired && (
                      <DeployLink
                        organizationId={organizationId}
                        summary={row.desired}
                        workload={row.workload_key}
                      />
                    )}
                    {installedDiffers && (
                      <DeployLink
                        organizationId={organizationId}
                        summary={row.installed!}
                        workload={row.workload_key}
                      />
                    )}
                  </td>
                  <td className="whitespace-nowrap px-4 py-3">
                    {SYNC_LABELS[row.sync_status] ?? row.sync_status}
                    {row.sync_status === "updating" ? ` (${row.progress_percent}%)` : ""}
                    {row.kind === "os_update" && osPhaseLabel(row.phase) && (
                      <span className="block text-xs text-muted-foreground">
                        {osPhaseLabel(row.phase)}
                      </span>
                    )}
                  </td>
                  <td className="max-w-[16rem] px-4 py-3">
                    {row.stopped_by_user ? (
                      <StoppedBadge />
                    ) : (
                      <HealthBadge status={row.health} stale={!deviceOnline} />
                    )}
                    {row.reported_at && (
                      <p className="mt-1 whitespace-nowrap text-xs text-muted-foreground">
                        reported {formatRelativeTime(row.reported_at)}
                      </p>
                    )}
                    {row.last_error && (
                      <p
                        className="mt-1 line-clamp-3 break-all text-xs text-destructive"
                        title={row.last_error}
                      >
                        {row.last_error}
                      </p>
                    )}
                    {canViewLogs && (row.health === "unhealthy" || row.last_error) && (
                      <Link
                        to={deviceLogsHref(organizationId, deviceId, {
                          kind: row.kind,
                          workloadKey: row.workload_key,
                        })}
                        className="mt-1 inline-block whitespace-nowrap text-xs text-link hover:underline"
                      >
                        View logs
                      </Link>
                    )}
                  </td>
                  {showActions && (
                    <td className="px-4 py-3">
                      <div className="flex flex-wrap items-center justify-end gap-2">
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
                                : `Update to ${row.newer!.version}`}
                            </Link>
                          </Button>
                        )}
                        {app && (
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
                  )}
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </div>
  );
}
