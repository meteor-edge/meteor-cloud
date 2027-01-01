import { useEffect, useRef, useState, type ReactNode } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";

import { ApiError } from "@/api/http";
import {
  getHubApp,
  getHubInstalled,
  rollbackHubApp,
  uninstallHubApp,
  updateHubApp,
  type HubApp,
  type HubInstalledApp,
} from "@/api/hub";
import { HubInstallSheet } from "@/components/hub/HubInstallSheet";
import { installState } from "@/components/hub/installState";
import { httpsMessage, httpsPending } from "@/components/fleet/httpsStatus";
import { Button } from "@/components/ui/button";

function message(error: unknown, fallback: string): string {
  return error instanceof ApiError ? error.message : fallback;
}

function SettingsSheet({
  token,
  organizationId,
  item,
  titles,
  onClose,
}: {
  token: string;
  organizationId: string;
  item: HubInstalledApp;
  titles: Record<string, string>;
  onClose: () => void;
}) {
  const app = useQuery({
    queryKey: ["hub-app", organizationId, item.app, token],
    queryFn: () => getHubApp(token, organizationId, item.app),
  });
  const installed = useQuery({
    queryKey: ["hub-installed-app", organizationId, item.device_id, item.app, token],
    queryFn: () => getHubInstalled(token, organizationId, item.device_id, item.app),
    gcTime: 0,
  });
  if (app.data && installed.data) {
    return (
      <HubInstallSheet
        token={token}
        organizationId={organizationId}
        app={app.data}
        titles={titles}
        installed={installed.data}
        onClose={onClose}
      />
    );
  }
  return (
    <div className="fixed inset-0 z-50 flex justify-end bg-black/40">
      <div
        role="dialog"
        aria-modal="true"
        aria-label="Settings"
        className="h-full w-full max-w-3xl border-l border-border bg-card p-6"
      >
        <p className="text-sm text-muted-foreground">
          {app.isError || installed.isError
            ? "Could not load the settings."
            : "Loading settings..."}
        </p>
        <Button className="mt-4" variant="secondary" onClick={onClose}>
          Close
        </Button>
      </div>
    </div>
  );
}

/** A question over the page; the safe choice has the focus. Stays open while the request runs. */
function ConfirmDialog({
  label,
  title,
  busy,
  onConfirm,
  onClose,
  children,
}: {
  /** Names the dialog and its button. */
  label: string;
  title: string;
  busy: boolean;
  onConfirm: () => void;
  onClose: () => void;
  children: ReactNode;
}) {
  const cancel = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    const opener = document.activeElement as HTMLElement | null;
    cancel.current?.focus();
    return () => opener?.focus?.();
  }, []);
  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4"
      onKeyDown={(event) => {
        if (event.key === "Escape" && !busy) onClose();
        if (event.key !== "Tab") return;
        // Tab stays inside: from the last control to the first, and back.
        const controls = [
          ...event.currentTarget.querySelectorAll<HTMLElement>("a[href], input, button"),
        ].filter((control) => !control.matches(":disabled"));
        const [from, to] = event.shiftKey ? [0, -1] : [-1, 0];
        if (document.activeElement === controls.at(from)) {
          event.preventDefault();
          controls.at(to)?.focus();
        }
      }}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label={label}
        className="max-h-[90vh] w-full max-w-lg overflow-y-auto rounded-lg border border-border bg-card p-6 text-sm shadow-lg"
      >
        <h2 className="text-base font-semibold">{title}</h2>
        {children}
        <div className="mt-4 flex gap-2">
          <Button size="sm" disabled={busy} onClick={onConfirm}>
            {label}
          </Button>
          <Button ref={cancel} size="sm" variant="secondary" disabled={busy} onClick={onClose}>
            Cancel
          </Button>
        </div>
      </div>
    </div>
  );
}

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
  const [deleteData, setDeleteData] = useState(false);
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
  const rollback = useMutation({
    mutationFn: (item: HubInstalledApp) =>
      rollbackHubApp(token, organizationId, item.device_id, item.app, item.deployment_id),
    onSuccess: (result, item) => {
      setGoingBack(null);
      setNotice(`Putting ${item.title} ${result.version} back on ${item.device_name}.`);
      void refresh();
    },
    onError: (error) => {
      setGoingBack(null);
      setNotice(message(error, "The rollback failed."));
      void refresh();
    },
  });
  const uninstall = useMutation({
    mutationFn: (item: HubInstalledApp) =>
      uninstallHubApp(token, organizationId, item.device_id, item.app, deleteData),
    onSuccess: (result, item) => {
      const others = result.removed
        .filter((slug) => slug !== item.app)
        .map((slug) => titles[slug] ?? slug);
      setNotice(
        `Removing ${item.title} from ${item.device_name}` +
          (others.length ? `, and ${others.join(" and ")}, which nothing else needs.` : "."),
      );
      setRemoving(null);
      void refresh();
    },
    onError: (error) => {
      setRemoving(null);
      setNotice(message(error, "The uninstall failed."));
    },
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
                          onClick={() => {
                            setDeleteData(false);
                            setRemoving(item);
                          }}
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
        <ConfirmDialog
          label="Uninstall"
          title={`Uninstall ${removing.title} from ${removing.device_name}?`}
          busy={uninstall.isPending}
          onConfirm={() => uninstall.mutate(removing)}
          onClose={() => setRemoving(null)}
        >
          <p className="mt-1 text-muted-foreground">
            The local broker and the bridge go too when no other MeteorHub app on the device needs
            them.
          </p>
          <label className="mt-3 flex items-center gap-2">
            <input
              type="checkbox"
              checked={deleteData}
              onChange={(event) => setDeleteData(event.target.checked)}
            />
            Also delete the data on the device
          </label>
          {deleteData && (
            <p className="mt-1 text-muted-foreground">
              This also deletes the data of the broker and the bridge when they go, with anything
              not sent to MeteorCloud yet. It cannot be undone.
            </p>
          )}
        </ConfirmDialog>
      )}

      {goingBack && (
        <ConfirmDialog
          label="Roll back"
          title={`Put ${goingBack.title} ${goingBack.previous_version} back on ${goingBack.device_name}?`}
          busy={rollback.isPending}
          onConfirm={() => rollback.mutate(goingBack)}
          onClose={() => setGoingBack(null)}
        >
          <p className="mt-1 text-muted-foreground">
            The device installs the earlier version again, with the settings and passwords it had
            then. Its data stays. An app that changed its data for the newer version may not read it
            any more.
          </p>
        </ConfirmDialog>
      )}

      {settings && (
        <SettingsSheet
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
