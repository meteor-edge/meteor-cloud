import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";

import { listDeviceGroupApps, type GroupApp } from "@/api/fleet";
import { listHubApps } from "@/api/hub";
import { deploymentPath, deployPath } from "@/components/deployments/deployLinks";
import { HealthBadge } from "@/components/fleet/StatusBadge";
import { LoadingRow } from "@/components/ui/loading";
import { RefreshButton } from "@/components/ui/refresh-button";
import { useRefreshAction } from "@/components/ui/use-refresh-action";
import { cn, formatRelativeTime } from "@/lib/utils";
import { versionLabel } from "@/lib/versions";

const HUB_KEY = "hub-";

/** The most urgent state among the devices that have the app. */
function AppStatus({ app }: { app: GroupApp }) {
  const text =
    app.problems > 0
      ? `${app.problems} with a problem`
      : app.pending > 0
        ? `${app.pending} installing`
        : app.stopped > 0
          ? `${app.stopped} stopped`
          : null;
  if (app.devices === 0) {
    return <span className="text-xs text-muted-foreground">Not installed</span>;
  }
  if (text === null) {
    return <HealthBadge status={app.healthy === app.devices ? "healthy" : "unknown"} />;
  }
  return (
    <span
      className={cn(
        "rounded-full px-2.5 py-0.5 text-xs font-medium",
        app.problems > 0 ? "bg-ember text-midnight" : "bg-muted text-muted-foreground",
      )}
    >
      {text}
    </span>
  );
}

/** The apps on a group's devices, one row per app; its name opens the Deploy. */
export function DeviceGroupApps({
  token,
  organizationId,
  groupId,
  deviceCount,
  canDeploy,
}: {
  token: string;
  organizationId: string;
  groupId: string;
  deviceCount: number;
  canDeploy: boolean;
}) {
  const appsQuery = useQuery({
    queryKey: ["device-group-apps", organizationId, groupId, token],
    queryFn: () => listDeviceGroupApps(token, organizationId, groupId),
    refetchInterval: (query) => (query.state.data?.some((app) => app.pending > 0) ? 5_000 : 30_000),
  });
  const apps = appsQuery.data ?? [];
  const hubApps = useQuery({
    queryKey: ["hub-apps", organizationId, token],
    queryFn: () => listHubApps(token, organizationId),
    enabled: apps.some((app) => app.workload_key.startsWith(HUB_KEY)),
  });
  const titles = new Map((hubApps.data ?? []).map((app) => [HUB_KEY + app.slug, app.title]));
  const { refreshing, refresh } = useRefreshAction(() => appsQuery.refetch());

  return (
    <div className="space-y-2">
      <div className="flex justify-end">
        <RefreshButton label="Refresh apps" spinning={refreshing} onClick={() => void refresh()} />
      </div>
      <div className="overflow-x-auto rounded-lg border border-border bg-card shadow-glow">
        <table className="min-w-full text-left text-sm">
          <thead className="border-b border-border bg-background text-xs uppercase tracking-wide text-muted-foreground">
            <tr>
              <th className="px-4 py-3 font-semibold">App</th>
              <th className="px-4 py-3 font-semibold">Version</th>
              <th className="px-4 py-3 font-semibold">Devices</th>
              <th className="px-4 py-3 font-semibold">Status</th>
              <th className="px-4 py-3 font-semibold">Deployed</th>
            </tr>
          </thead>
          <tbody>
            {appsQuery.isLoading && <LoadingRow colSpan={5} label="Loading apps…" />}
            {!appsQuery.isLoading && apps.length === 0 && (
              <tr>
                <td className="px-4 py-6 text-center text-muted-foreground" colSpan={5}>
                  {appsQuery.isError ? (
                    "Could not load the apps."
                  ) : deviceCount === 0 ? (
                    "No devices in this group yet. Add some, then deploy apps to the group."
                  ) : (
                    <>
                      No apps on the devices of this group yet.
                      {canDeploy && (
                        <>
                          {" "}
                          <Link
                            to={deployPath(organizationId, {})}
                            className="text-link hover:underline"
                          >
                            Deploy an app
                          </Link>{" "}
                          and choose this group as its target.
                        </>
                      )}
                    </>
                  )}
                </td>
              </tr>
            )}
            {apps.map((app) => (
              <tr key={app.workload_key} className="border-b border-border last:border-0">
                <td className="max-w-[18rem] px-4 py-3 font-medium">
                  <Link
                    to={deploymentPath(organizationId, app.deployment_id)}
                    className="block truncate text-link hover:underline"
                    title={titles.get(app.workload_key) ?? app.workload_key}
                  >
                    {titles.get(app.workload_key) ?? app.workload_key}
                  </Link>
                </td>
                <td
                  className="whitespace-nowrap px-4 py-3 font-mono text-xs"
                  title={`${app.name} ${app.version}`}
                >
                  {versionLabel(app.version)}
                  {app.other_versions > 0 && (
                    <span className="font-sans text-muted-foreground">
                      {" "}
                      ({app.other_versions} on another version)
                    </span>
                  )}
                </td>
                <td className="whitespace-nowrap px-4 py-3">
                  {app.devices} of {deviceCount}
                </td>
                <td className="whitespace-nowrap px-4 py-3">
                  <AppStatus app={app} />
                </td>
                <td className="whitespace-nowrap px-4 py-3 text-muted-foreground">
                  {formatRelativeTime(app.deployed_at)}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
