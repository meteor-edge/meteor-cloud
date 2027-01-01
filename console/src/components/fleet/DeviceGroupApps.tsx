import { Fragment, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";

import {
  addDeviceGroupApp,
  listDeviceGroupApps,
  removeDeviceGroupApp,
  type GroupApp,
} from "@/api/fleet";
import { ApiError } from "@/api/http";
import { listHubApps } from "@/api/hub";
import { deploymentPath, deployPath } from "@/components/deployments/deployLinks";
import { GroupAppInstall } from "@/components/fleet/GroupAppInstall";
import { HealthBadge } from "@/components/fleet/StatusBadge";
import { Button } from "@/components/ui/button";
import { LoadingRow } from "@/components/ui/loading";
import { Menu } from "@/components/ui/menu";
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

/**
 * The apps a group should have, then those that only some of its devices have; its name opens the
 * Deploy. Installing where an app is missing is a person's choice: nothing happens by itself.
 */
export function DeviceGroupApps({
  token,
  organizationId,
  groupId,
  deviceCount,
  canDeploy,
  canInstallHub = false,
}: {
  token: string;
  organizationId: string;
  groupId: string;
  deviceCount: number;
  canDeploy: boolean;
  canInstallHub?: boolean;
}) {
  const queryClient = useQueryClient();
  const [notice, setNotice] = useState<string | null>(null);
  const [installing, setInstalling] = useState<GroupApp | null>(null);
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
  const titleOf = (app: GroupApp) => titles.get(app.workload_key) ?? app.workload_key;
  const { refreshing, refresh } = useRefreshAction(() => appsQuery.refetch());

  const changed = (text: string) => {
    setNotice(text);
    void queryClient.invalidateQueries({ queryKey: ["device-group-apps", organizationId] });
  };
  const change = useMutation({
    mutationFn: async ({ app, add }: { app: GroupApp; add: boolean }) => {
      if (add) await addDeviceGroupApp(token, organizationId, groupId, app.deployment_id);
      else await removeDeviceGroupApp(token, organizationId, groupId, app.workload_key);
    },
    onSuccess: (_, { app, add }) =>
      changed(
        add
          ? `${titleOf(app)} is on the group's list now.`
          : `${titleOf(app)} is off the group's list. Devices that have it keep it.`,
      ),
    onError: (error) =>
      changed(error instanceof ApiError ? error.message : "Could not change the group's list."),
  });

  const columns = canDeploy ? 6 : 5;
  const sections = [
    { title: null, apps: apps.filter((app) => app.saved) },
    { title: "On some devices, not on the group's list", apps: apps.filter((app) => !app.saved) },
  ];

  return (
    <div className="space-y-2">
      <div className="flex items-start justify-between gap-3">
        <p className="text-sm text-muted-foreground">
          What the devices of this group should have. A Deploy to the group adds its app; nothing is
          installed on a device that joins until you choose to.
        </p>
        <RefreshButton label="Refresh apps" spinning={refreshing} onClick={() => void refresh()} />
      </div>
      {notice && (
        <p role="status" className="rounded-md border border-border bg-card px-3 py-2 text-sm">
          {notice}
        </p>
      )}
      <div className="overflow-x-auto rounded-lg border border-border bg-card shadow-glow">
        <table className="min-w-full text-left text-sm">
          <thead className="border-b border-border bg-background text-xs uppercase tracking-wide text-muted-foreground">
            <tr>
              <th className="px-4 py-3 font-semibold">App</th>
              <th className="px-4 py-3 font-semibold">Version</th>
              <th className="px-4 py-3 font-semibold">Devices</th>
              <th className="px-4 py-3 font-semibold">Status</th>
              <th className="px-4 py-3 font-semibold">Deployed</th>
              {canDeploy && (
                <th className="px-4 py-3">
                  <span className="sr-only">Actions</span>
                </th>
              )}
            </tr>
          </thead>
          <tbody>
            {appsQuery.isLoading && <LoadingRow colSpan={columns} label="Loading apps…" />}
            {!appsQuery.isLoading && apps.length === 0 && (
              <tr>
                <td className="px-4 py-6 text-center text-muted-foreground" colSpan={columns}>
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
            {sections.map(
              (section) =>
                section.apps.length > 0 && (
                  <Fragment key={section.title ?? "list"}>
                    {section.title && (
                      <tr className="border-b border-border bg-muted/40">
                        <th
                          colSpan={columns}
                          scope="colgroup"
                          className="px-4 py-2 text-left text-xs font-medium text-muted-foreground"
                        >
                          {section.title}
                        </th>
                      </tr>
                    )}
                    {section.apps.map((app) => (
                      <tr key={app.workload_key} className="border-b border-border last:border-0">
                        <td className="max-w-[14rem] px-4 py-3 font-medium">
                          <Link
                            to={deploymentPath(organizationId, app.deployment_id)}
                            className="block truncate text-link hover:underline"
                            title={titleOf(app)}
                          >
                            {titleOf(app)}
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
                              ({app.other_versions} on another)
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
                        {canDeploy && (
                          <td className="whitespace-nowrap px-4 py-3">
                            <div className="flex items-center justify-end gap-2">
                              {app.saved && app.missing > 0 && (!app.hub_app || canInstallHub) && (
                                <Button
                                  type="button"
                                  size="sm"
                                  aria-label={`Install ${titleOf(app)} on ${app.missing} missing`}
                                  onClick={() => setInstalling(app)}
                                >
                                  Install on {app.missing} missing
                                </Button>
                              )}
                              <Menu
                                label={`More actions for ${titleOf(app)}`}
                                items={[
                                  app.saved
                                    ? {
                                        label: "Remove from the group's list",
                                        onSelect: () => change.mutate({ app, add: false }),
                                      }
                                    : {
                                        label: "Add to the group's list",
                                        onSelect: () => change.mutate({ app, add: true }),
                                      },
                                ]}
                              />
                            </div>
                          </td>
                        )}
                      </tr>
                    ))}
                  </Fragment>
                ),
            )}
          </tbody>
        </table>
      </div>
      {installing && (
        <GroupAppInstall
          token={token}
          organizationId={organizationId}
          groupId={groupId}
          app={installing}
          title={titleOf(installing)}
          onDone={(text) => {
            setInstalling(null);
            changed(text);
          }}
          onClose={() => {
            setInstalling(null);
            // A MeteorHub form installs by itself before it closes.
            void queryClient.invalidateQueries({ queryKey: ["device-group-apps", organizationId] });
          }}
        />
      )}
    </div>
  );
}
