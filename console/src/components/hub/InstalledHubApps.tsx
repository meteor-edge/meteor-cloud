import { useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";

import { updateHubApp, type HubApp, type HubInstalledApp } from "@/api/hub";
import {
  HubRollbackDialog,
  HubSettingsSheet,
  HubUninstallDialog,
  message,
} from "@/components/hub/HubAppDialogs";
import { installState } from "@/components/hub/installState";
import { httpsMessage, httpsPending } from "@/components/fleet/httpsStatus";
import { Button } from "@/components/ui/button";

/** Hub apps on devices, with Update, Settings and Uninstall for the apps users installed. */
export function InstalledHubApps({
  token,
  organizationId,
  items,
  now,
  apps,
  canInstall,
  canUninstall,
  canRollback = false,
}: {
  token: string;
  organizationId: string;
  items: HubInstalledApp[];
  /** When items were read: also re-renders the elapsed time when nothing else changed. */
  now: number;
  apps: HubApp[];
  canInstall: boolean;
  canUninstall: boolean;
  /** hub.install and deployment.rollback. */
  canRollback?: boolean;
}) {
  const queryClient = useQueryClient();
  const [settings, setSettings] = useState<HubInstalledApp | null>(null);
  const [removing, setRemoving] = useState<HubInstalledApp | null>(null);
  const [goingBack, setGoingBack] = useState<HubInstalledApp | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const titles = Object.fromEntries(apps.map((app) => [app.slug, app.title]));
  const hidden = new Set(apps.filter((app) => app.hidden).map((app) => app.slug));
  const refresh = () => {
    // The platform admin's list counts the devices of each app.
    void queryClient.invalidateQueries({ queryKey: ["hub-published"] });
    return queryClient.invalidateQueries({ queryKey: ["hub-installed", organizationId] });
  };

  const update = useMutation({
    mutationFn: (item: HubInstalledApp) =>
      updateHubApp(token, organizationId, item.device_id, item.app),
    onSuccess: (_, item) => {
      setNotice(`Updating ${item.title} on ${item.device_name}.`);
      void refresh();
    },
    onError: (error) => setNotice(message(error, "The update failed.")),
  });

  if (items.length === 0) {
    return <p className="text-sm text-muted-foreground">No MeteorHub app is installed yet.</p>;
  }
  return (
    <div className="space-y-3">
      {notice && (
        <p role="status" className="rounded-md border border-border bg-card px-3 py-2 text-sm">
          {notice}
        </p>
      )}
      <table className="w-full text-sm">
        <thead>
          <tr className="text-left text-muted-foreground">
            <th className="py-2 font-medium">App</th>
            <th className="py-2 font-medium">Device</th>
            <th className="py-2 font-medium">Version</th>
            <th className="py-2 font-medium">State</th>
            <th className="py-2 font-medium">
              <span className="sr-only">Actions</span>
            </th>
          </tr>
        </thead>
        <tbody>
          {items.map((item) => {
            const own = !hidden.has(item.app);
            const outdated = item.latest_version !== item.version;
            const state = installState(item, now);
            return (
              <tr key={`${item.device_id}-${item.app}`} className="border-t border-border">
                <td className="py-2">{item.title}</td>
                <td className="py-2">
                  <Link
                    className="underline"
                    to={`/organizations/${organizationId}/devices/${item.device_id}`}
                  >
                    {item.device_name}
                  </Link>
                </td>
                <td className="py-2">
                  {item.running_version ? (
                    <>
                      {item.running_version}
                      <span className="ml-2 text-xs text-muted-foreground">
                        {item.version} did not start
                      </span>
                    </>
                  ) : (
                    item.version
                  )}
                  {item.variant && (
                    <span className="ml-2 text-xs text-muted-foreground">{item.variant} build</span>
                  )}
                  {outdated && (
                    <span className="ml-2 text-xs text-muted-foreground">
                      {item.latest_version} available
                    </span>
                  )}
                </td>
                <td className="py-2">
                  {/* The deployment page has its history and Rollback. */}
                  <Link
                    className="underline"
                    to={`/organizations/${organizationId}/deployments/${item.deployment_id}`}
                  >
                    {state.label}
                  </Link>
                  {state.detail && (
                    <p className="mt-1 max-w-xs text-xs text-muted-foreground">{state.detail}</p>
                  )}
                  {item.last_error && (
                    <p className="mt-1 max-w-xs text-xs text-muted-foreground">{item.last_error}</p>
                  )}
                </td>
                <td className="py-2">
                  {own && (
                    <div className="flex flex-wrap justify-end gap-1">
                      {item.url && httpsPending(item) && (
                        <span className="self-center text-xs text-muted-foreground">
                          {httpsMessage(item)}
                        </span>
                      )}
                      {item.url && !httpsPending(item) && (
                        <a
                          className="inline-flex h-8 items-center rounded-md border border-border px-3 text-sm"
                          href={item.url}
                          target="_blank"
                          rel="noopener noreferrer"
                          aria-label={`Open ${item.title} on ${item.device_name}`}
                        >
                          Open
                        </a>
                      )}
                      {canInstall && outdated && (
                        <Button
                          size="sm"
                          disabled={update.isPending}
                          aria-label={`Update ${item.title} on ${item.device_name}`}
                          onClick={() => update.mutate(item)}
                        >
                          Update
                        </Button>
                      )}
                      {canRollback && item.previous_version && (
                        <Button
                          size="sm"
                          variant="secondary"
                          aria-label={`Roll back ${item.title} on ${item.device_name}`}
                          onClick={() => setGoingBack(item)}
                        >
                          Roll back
                        </Button>
                      )}
                      {canInstall && (
                        <Button
                          size="sm"
                          variant="secondary"
                          aria-label={`Settings of ${item.title} on ${item.device_name}`}
                          onClick={() => setSettings(item)}
                        >
                          Settings
                        </Button>
                      )}
                      {canUninstall && (
                        <Button
                          size="sm"
                          variant="ghost"
                          aria-label={`Uninstall ${item.title} from ${item.device_name}`}
                          onClick={() => setRemoving(item)}
                        >
                          Uninstall
                        </Button>
                      )}
                    </div>
                  )}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>

      {removing && (
        <HubUninstallDialog
          token={token}
          organizationId={organizationId}
          item={removing}
          titles={titles}
          onDone={(text) => {
            setRemoving(null);
            setNotice(text);
            void refresh();
          }}
          onClose={() => setRemoving(null)}
        />
      )}

      {goingBack && (
        <HubRollbackDialog
          token={token}
          organizationId={organizationId}
          item={goingBack}
          onDone={(text) => {
            setGoingBack(null);
            setNotice(text);
            void refresh();
          }}
          onClose={() => setGoingBack(null)}
        />
      )}

      {settings && (
        <HubSettingsSheet
          token={token}
          organizationId={organizationId}
          item={settings}
          titles={titles}
          onClose={() => {
            setSettings(null);
            void refresh();
          }}
        />
      )}
    </div>
  );
}
