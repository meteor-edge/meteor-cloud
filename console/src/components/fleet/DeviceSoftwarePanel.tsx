import { useState, type ReactNode } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, ArrowUpCircle, Clock, ExternalLink, RefreshCw, Rocket } from "lucide-react";
import { createPortal } from "react-dom";
import { Link } from "react-router-dom";

import {
  getGroupAppsOfDevice,
  installDeviceGroupApp,
  listDeviceSoftware,
  listEndpoints,
  type DeviceGroupApp,
  type DeviceSoftware,
} from "@/api/fleet";
import { ApiError } from "@/api/http";
import { listHubApps, listHubInstalled } from "@/api/hub";
import { installState, isInstalling } from "@/components/hub/installState";
import { DeployAppSheet } from "@/components/apps/DeployAppSheet";
import { DeployedAppActions } from "@/components/apps/DeployedAppActions";
import { HubAppActions } from "@/components/apps/HubAppActions";
import { deploymentPath, deployPath, isRemovedKind } from "@/components/deployments/deployLinks";
import { osPhaseLabel } from "@/lib/osUpdate";
import { httpsMessage, httpsPending } from "@/components/fleet/httpsStatus";
import { PublicUrlLink } from "@/components/fleet/PublicUrlLink";
import { HealthBadge, StoppedBadge } from "@/components/fleet/StatusBadge";
import { Button } from "@/components/ui/button";
import { Loading } from "@/components/ui/loading";
import { deviceLogsHref } from "@/lib/logSources";
import { cn, formatRelativeTime } from "@/lib/utils";
import { shortVersion, versionLabel } from "@/lib/versions";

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

/** MeteorHub apps run under this name; what is still unknown about them is not guessed. */
/** Installed from MeteorHub; a name that starts with "hub-" says nothing. */
const isHubApp = (row: DeviceSoftware) => Boolean((row.desired ?? row.installed)?.hub_app);

/** When the workload was last deployed (ISO, sorts as text); the newest Deploy is listed first. */
function deployedAt(row: DeviceSoftware): string {
  return row.desired?.deployed_at ?? row.installed?.deployed_at ?? row.created_at;
}

/**
 * The row's status: the rollout while it is not in sync, else the runtime health. A rollout
 * that is not in sync still shows an app that is down or stopped. The error links to the
 * software page, where it is shown whole.
 */
function RowStatus({
  row,
  deviceOnline,
  detailHref,
  install,
}: {
  row: DeviceSoftware;
  /** How far the install of a MeteorHub app is, in words. */
  install?: { label: string; detail?: string };
  deviceOnline: boolean;
  detailHref: string;
}) {
  const phase = row.kind === "os_update" ? osPhaseLabel(row.phase) : null;
  const details = [
    install?.detail,
    row.last_error,
    row.reported_at ? `Reported ${formatRelativeTime(row.reported_at)}` : null,
  ]
    .filter(Boolean)
    .join("\n");
  const health = row.stopped_by_user ? (
    <StoppedBadge />
  ) : (
    <HealthBadge status={row.health} stale={!deviceOnline} />
  );
  let badges: ReactNode;
  if (row.sync_status !== "in_sync") {
    const failed = row.sync_status === "failed" || row.sync_status === "rolled_back";
    badges = (
      <>
        <span
          className={cn(
            "inline-flex shrink-0 items-center rounded-full px-2.5 py-0.5 text-xs font-medium",
            failed ? "bg-ember text-midnight" : "bg-muted text-muted-foreground",
          )}
        >
          {install?.label ?? SYNC_LABELS[row.sync_status] ?? row.sync_status}
          {row.sync_status === "updating" && !install ? ` (${row.progress_percent}%)` : ""}
        </span>
        {(row.stopped_by_user || row.health === "unhealthy") && health}
      </>
    );
  } else {
    badges = health;
  }
  return (
    <span className="flex min-w-0 items-center gap-1.5" title={details || undefined}>
      {badges}
      {phase && <span className="shrink-0 text-xs text-muted-foreground">{phase}</span>}
      {row.last_error && (
        <Link
          to={detailHref}
          className="flex min-w-0 items-center gap-1 text-xs text-ember hover:underline"
        >
          <AlertTriangle aria-hidden className="h-3.5 w-3.5 shrink-0" />
          <span className="truncate">{row.last_error}</span>
        </Link>
      )}
    </span>
  );
}

type DeviceSoftwarePanelProps = {
  token: string;
  organizationId: string;
  deviceId: string;
  canDeploy?: boolean;
  canRollback?: boolean;
  canUninstall?: boolean;
  /** hub.install: MeteorHub apps are offered, and changed on their row. */
  canInstallHub?: boolean;
  /** artifact.create: Deploy app also offers New app. */
  canCreateApp?: boolean;
  /** When false, health is shown as stale: the last report may no longer be true. */
  deviceOnline?: boolean;
  /** Unhealthy rows get a "View logs" link to this workload's logs on the Access tab. */
  canViewLogs?: boolean;
  /** Title and description, shown on the left of the toolbar. */
  header?: ReactNode;
};

export function DeviceSoftwarePanel({
  token,
  organizationId,
  deviceId,
  canDeploy = false,
  canRollback = false,
  canUninstall = false,
  canInstallHub = false,
  canCreateApp = false,
  deviceOnline = true,
  canViewLogs = false,
  header,
}: DeviceSoftwarePanelProps) {
  const queryClient = useQueryClient();
  const softwareQuery = useQuery({
    queryKey: ["device-software", organizationId, deviceId, token],
    queryFn: () => listDeviceSoftware(token, organizationId, deviceId),
    enabled: Boolean(token && organizationId && deviceId),
    // Together with the group's apps below: an install moves an app from that list to this one.
    refetchInterval: 30_000,
  });

  // A failure here only hides the links; the software list still works without them.
  const endpointsQuery = useQuery({
    queryKey: ["endpoints", organizationId, deviceId, token],
    queryFn: () => listEndpoints(token, organizationId, deviceId),
    enabled: Boolean(token && organizationId && deviceId),
    // Like the device page: availability changes on the server while this stays open.
    refetchInterval: 15_000,
  });

  const [picking, setPicking] = useState(false);
  // What the device's group should have. A failure only hides that part.
  const groupQuery = useQuery({
    queryKey: ["device-group-apps-of", organizationId, deviceId, token],
    queryFn: () => getGroupAppsOfDevice(token, organizationId, deviceId),
    refetchInterval: 30_000,
    enabled: Boolean(token && organizationId && deviceId),
  });
  const [hubInstall, setHubInstall] = useState<string | null>(null);
  const groupInstall = useMutation({
    mutationFn: (app: DeviceGroupApp) =>
      installDeviceGroupApp(token, organizationId, groupQuery.data!.group_id, app.workload_key, [
        deviceId,
      ]),
    onSuccess: (result, app) =>
      changed(
        result.skipped[0]?.reason ?? `Installing ${titleOf(app)} ${versionLabel(app.version)}.`,
      ),
    onError: (error) =>
      changed(error instanceof ApiError ? error.message : "Could not install the app."),
  });
  const install = (app: DeviceGroupApp) =>
    app.hub_app ? setHubInstall(app.hub_app) : groupInstall.mutate(app);
  const [notice, setNotice] = useState<string | null>(null);
  // A failure of either only means that MeteorHub apps get no actions here.
  const hubInstalledQuery = useQuery({
    queryKey: ["hub-installed", organizationId, deviceId, token],
    queryFn: () => listHubInstalled(token, organizationId, deviceId),
    enabled: Boolean(token && organizationId && deviceId && canDeploy),
    refetchInterval: (query) => (query.state.data?.some(isInstalling) ? 5_000 : 15_000),
  });
  const hubApps = useQuery({
    queryKey: ["hub-apps", organizationId, token],
    queryFn: () => listHubApps(token, organizationId),
    enabled: Boolean(
      hubInstalledQuery.data?.length || groupQuery.data?.apps.some((app) => app.hub_app),
    ),
  });
  const hubTitles = Object.fromEntries((hubApps.data ?? []).map((app) => [app.slug, app.title]));
  const helpers = new Set((hubApps.data ?? []).filter((app) => app.hidden).map((app) => app.slug));
  const hubByKey = new Map((hubInstalledQuery.data ?? []).map((item) => [item.workload_key, item]));

  const items = [...(softwareQuery.data ?? [])].sort(
    (a, b) =>
      deployedAt(b).localeCompare(deployedAt(a)) || a.workload_key.localeCompare(b.workload_key),
  );
  const group = groupQuery.data;
  const groupByKey = new Map((group?.apps ?? []).map((app) => [app.workload_key, app]));
  const titleOf = (app: DeviceGroupApp) =>
    (app.hub_app && hubTitles[app.hub_app]) || app.workload_key;
  const listed = new Set(items.map((row) => row.workload_key));
  // Only once both lists are there: until then an app could look missing that is not.
  const missing = softwareQuery.isSuccess
    ? (group?.apps ?? []).filter((app) => !listed.has(app.workload_key))
    : [];
  const availableEndpoints = (endpointsQuery.data ?? []).filter(
    (endpoint) => endpoint.enabled && endpoint.availability === "ready",
  );
  /** The Deploy wizard with the newer version, this device, and the settings of the current Deploy. */
  const updateHref = (row: DeviceSoftware) =>
    deployPath(organizationId, {
      artifactId: row.newer!.artifact_id,
      deviceId,
      from: row.desired_deployment_id,
    });

  const refresh = () =>
    void Promise.all([
      softwareQuery.refetch(),
      endpointsQuery.refetch(),
      groupQuery.refetch(),
      queryClient.invalidateQueries({ queryKey: ["hub-installed", organizationId] }),
    ]);
  const changed = (text?: string) => {
    setNotice(text ?? null);
    refresh();
  };

  const deployButton = (
    <Button type="button" size="sm" onClick={() => setPicking(true)}>
      Deploy app
    </Button>
  );
  const sheet =
    (picking || hubInstall) &&
    // On the page itself: inside the blurred card it would cover only the card.
    createPortal(
      <DeployAppSheet
        token={token}
        organizationId={organizationId}
        deviceId={deviceId}
        canInstallHub={canInstallHub}
        canCreate={canCreateApp}
        installedHubApps={(hubInstalledQuery.data ?? []).map((item) => item.app)}
        hubApp={hubInstall ?? undefined}
        onClose={() => {
          setPicking(false);
          setHubInstall(null);
          refresh();
        }}
      />,
      document.body,
      // Keeps an open form when the first app arrives and the page changes below it.
      "deploy-sheet",
    );

  const toolbar = (
    <div className="flex flex-wrap items-start justify-between gap-3">
      <div className="min-w-0">{header}</div>
      <div className="flex flex-wrap items-center gap-2">
        <RefreshSoftwareButton fetching={softwareQuery.isFetching} onClick={refresh} />
        {canDeploy && items.length + missing.length > 0 && deployButton}
      </div>
    </div>
  );

  if (softwareQuery.isLoading) {
    return (
      <div className="space-y-4">
        {header}
        <Loading size="sm" label="Loading software…" />
      </div>
    );
  }

  if (softwareQuery.isLoadingError) {
    return (
      <div className="space-y-4">
        {toolbar}
        <p className="text-sm text-destructive">Could not load software.</p>
      </div>
    );
  }

  if (items.length === 0 && missing.length === 0) {
    return (
      <div className="space-y-4">
        {header}
        <div className="rounded-lg border border-dashed border-border bg-card/50 p-6 text-center">
          <p className="text-sm font-medium">No apps on this device yet</p>
          <p className="mt-1 text-sm text-muted-foreground">
            Deploy one of your apps or one from MeteorHub.
          </p>
          {canDeploy && <div className="mt-4">{deployButton}</div>}
        </div>
        {sheet}
      </div>
    );
  }

  return (
    <div className="space-y-4">
      {toolbar}
      {notice && (
        <p role="status" className="rounded-md border border-border bg-card px-3 py-2 text-sm">
          {notice}
        </p>
      )}
      <div className="overflow-x-auto rounded-md border border-border">
        <table className="w-full min-w-[720px] table-fixed text-left text-sm">
          <thead className="border-b border-border bg-muted/40 text-xs uppercase tracking-wide text-muted-foreground">
            <tr>
              <th className="w-[30%] px-4 py-2.5 font-medium">App</th>
              <th className="w-[18%] px-4 py-2.5 font-medium">Version</th>
              <th className="px-4 py-2.5 font-medium">Status</th>
              <th className="w-[17rem] px-4 py-2.5 text-right font-medium">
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
              const hubApp = hubByKey.get(row.workload_key);
              const canUpdate =
                canDeploy &&
                !hubApp &&
                !isRemovedKind(row.kind) &&
                row.newer &&
                row.sync_status !== "uninstalling";
              const running = row.installed ? row.installed.version : row.installed_version;
              // The device runs another Deploy or build: show it, with the build when that is all that differs.
              const runsOther = Boolean(
                running &&
                row.desired &&
                (running !== row.desired.version ||
                  (row.installed && row.installed.deployment_id !== row.desired.deployment_id)),
              );
              const runningLabel =
                running &&
                row.desired &&
                shortVersion(running) === shortVersion(row.desired.version)
                  ? running
                  : running && versionLabel(running);
              const detailHref = `/organizations/${organizationId}/devices/${deviceId}/software/${row.id}`;
              const groupApp = groupByKey.get(row.workload_key);
              // The group asks for another version, or its install did not work out here.
              const fromGroup =
                canDeploy &&
                groupApp &&
                // A MeteorHub app that is there has its own actions; a cancelled install has none.
                (!groupApp.hub_app || (canInstallHub && hubInstalledQuery.isSuccess && !hubApp)) &&
                !groupApp.reason &&
                (groupApp.state === "other_version" ||
                  groupApp.state === "failed" ||
                  groupApp.state === "missing") &&
                !["pending", "updating", "uninstalling"].includes(row.sync_status)
                  ? {
                      label:
                        groupApp.state === "other_version"
                          ? `Use the group's ${versionLabel(groupApp.version)}`
                          : `Install ${versionLabel(groupApp.version)}`,
                      onSelect: () => install(groupApp),
                    }
                  : null;
              const needsLogs = canViewLogs && (row.health === "unhealthy" || row.last_error);
              return (
                <tr key={row.id} className="border-b border-border last:border-0 hover:bg-muted/20">
                  <td className="max-w-0 px-4 py-2.5">
                    <div className="flex min-w-0 items-center gap-2">
                      <Link
                        to={detailHref}
                        className="truncate font-medium text-link hover:underline"
                        title={row.workload_key}
                      >
                        {hubApp?.title ?? row.workload_key}
                      </Link>
                      {groupApp && group && (
                        <span
                          className="max-w-[7rem] shrink-0 truncate rounded-full bg-muted px-2 py-0.5 text-xs text-muted-foreground"
                          title={`The group ${group.group_name} should have ${versionLabel(groupApp.version)}`}
                        >
                          {group.group_name}
                        </span>
                      )}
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
                          <span className="text-muted-foreground"> · runs {runningLabel}</span>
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
                    <RowStatus
                      row={row}
                      deviceOnline={deviceOnline}
                      detailHref={detailHref}
                      install={
                        hubApp &&
                        isInstalling(hubApp) &&
                        // The two lists load apart: only when both speak of the same install.
                        (row.sync_status === "pending" || row.sync_status === "updating") &&
                        hubApp.deployment_id === row.desired_deployment_id
                          ? installState(hubApp, hubInstalledQuery.dataUpdatedAt)
                          : undefined
                      }
                    />
                  </td>
                  <td className="px-4 py-2.5">
                    <div className="flex flex-wrap items-center justify-end gap-2">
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
                      {(row.desired ?? row.installed) && (
                        <Link
                          to={deploymentPath(
                            organizationId,
                            (row.desired ?? row.installed)!.deployment_id,
                          )}
                          aria-label={`Deploy of ${hubApp?.title ?? row.workload_key}`}
                          title="Open the Deploy it came with"
                          className="rounded p-1 text-muted-foreground hover:text-link"
                        >
                          <Rocket aria-hidden className="h-4 w-4" />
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
                      {fromGroup && !canUpdate && (
                        <Button
                          type="button"
                          size="sm"
                          variant="outline"
                          disabled={groupInstall.isPending}
                          onClick={fromGroup.onSelect}
                        >
                          {fromGroup.label}
                        </Button>
                      )}
                      {hubApp ? (
                        hubApps.data &&
                        !helpers.has(hubApp.app) && (
                          <HubAppActions
                            token={token}
                            organizationId={organizationId}
                            item={hubApp}
                            titles={hubTitles}
                            canInstall={canInstallHub}
                            canRollback={canInstallHub && canRollback}
                            canUninstall={canInstallHub && canUninstall}
                            onDone={changed}
                          />
                        )
                      ) : isHubApp(row) && !hubInstalledQuery.isSuccess ? null : (
                        <DeployedAppActions
                          token={token}
                          organizationId={organizationId}
                          row={row}
                          // A cancelled MeteorHub install: its settings are asked by the hub form.
                          canDeploy={canDeploy && !isHubApp(row)}
                          canRollback={canRollback}
                          canUninstall={canUninstall}
                          extraItems={fromGroup && canUpdate ? [fromGroup] : []}
                          onDone={changed}
                        />
                      )}
                    </div>
                  </td>
                </tr>
              );
            })}
            {group && missing.length > 0 && (
              <>
                <tr className="border-b border-border bg-muted/40">
                  <th
                    colSpan={4}
                    scope="colgroup"
                    className="max-w-0 truncate px-4 py-2 text-left text-xs font-medium text-muted-foreground"
                    title={group.group_name}
                  >
                    From group {group.group_name}, not on this device yet
                  </th>
                </tr>
                {missing.map((app) => {
                  const canInstall =
                    canDeploy &&
                    !app.reason &&
                    app.state !== "queued" &&
                    app.state !== "installed" &&
                    (!app.hub_app || canInstallHub);
                  // MeteorHub always installs its current version, which can be a later one.
                  const offered = hubApps.data?.find((item) => item.slug === app.hub_app)?.version;
                  const newer = offered !== app.version ? offered : undefined;
                  return (
                    <tr key={app.workload_key} className="border-b border-border last:border-0">
                      <td className="max-w-0 truncate px-4 py-2.5 font-medium" title={app.name}>
                        {titleOf(app)}
                      </td>
                      <td
                        className="max-w-0 truncate px-4 py-2.5 font-mono text-xs"
                        title={`${app.name} ${app.version}`}
                      >
                        {versionLabel(app.version)}
                      </td>
                      <td
                        className="max-w-0 truncate px-4 py-2.5 text-xs text-muted-foreground"
                        title={app.reason ?? undefined}
                      >
                        {app.reason
                          ? `Cannot run here: ${app.reason}`
                          : app.state === "queued"
                            ? "Waiting for its turn in the rollout"
                            : app.state === "installed"
                              ? "Installing"
                              : newer
                                ? `Not installed. MeteorHub installs ${versionLabel(newer)}`
                                : "Not installed"}
                      </td>
                      <td className="px-4 py-2.5 text-right">
                        {canInstall && (
                          <Button
                            type="button"
                            size="sm"
                            aria-label={`Install ${titleOf(app)}`}
                            disabled={groupInstall.isPending}
                            onClick={() => install(app)}
                          >
                            Install
                          </Button>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </>
            )}
          </tbody>
        </table>
      </div>
      {sheet}
    </div>
  );
}
