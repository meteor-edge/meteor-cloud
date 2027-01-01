import { useEffect, useRef, useState, type ReactNode } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";

import { ApiError } from "@/api/http";
import {
  getHubApp,
  getHubInstalled,
  rollbackHubApp,
  uninstallHubApp,
  type HubInstalledApp,
} from "@/api/hub";
import { HubInstallSheet } from "@/components/hub/HubInstallSheet";
import { Button } from "@/components/ui/button";

/** The server's words, or ``fallback`` when it gave none. */
export function message(error: unknown, fallback: string): string {
  return error instanceof ApiError ? error.message : fallback;
}

/** Settings of an installed app, on its device. */
export function HubSettingsSheet({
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

type DialogProps = {
  token: string;
  organizationId: string;
  item: HubInstalledApp;
  /** What happened, also after an error: the dialog is closed by then. */
  onDone: (notice: string) => void;
  onClose: () => void;
};

export function HubUninstallDialog({
  token,
  organizationId,
  item,
  titles,
  onDone,
  onClose,
}: DialogProps & { titles: Record<string, string> }) {
  const [deleteData, setDeleteData] = useState(false);
  const uninstall = useMutation({
    mutationFn: () => uninstallHubApp(token, organizationId, item.device_id, item.app, deleteData),
    onSuccess: (result) => {
      const others = result.removed
        .filter((slug) => slug !== item.app)
        .map((slug) => titles[slug] ?? slug);
      onDone(
        `Removing ${item.title} from ${item.device_name}` +
          (others.length ? `, and ${others.join(" and ")}, which nothing else needs.` : "."),
      );
    },
    onError: (error) => onDone(message(error, "The uninstall failed.")),
  });
  return (
    <ConfirmDialog
      label="Uninstall"
      title={`Uninstall ${item.title} from ${item.device_name}?`}
      busy={uninstall.isPending}
      onConfirm={() => uninstall.mutate()}
      onClose={onClose}
    >
      <p className="mt-1 text-muted-foreground">
        The local broker and the bridge go too when no other MeteorHub app on the device needs them.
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
          This also deletes the data of the broker and the bridge when they go, with anything not
          sent to MeteorCloud yet. It cannot be undone.
        </p>
      )}
    </ConfirmDialog>
  );
}

export function HubRollbackDialog({ token, organizationId, item, onDone, onClose }: DialogProps) {
  const rollback = useMutation({
    mutationFn: () =>
      rollbackHubApp(token, organizationId, item.device_id, item.app, item.deployment_id),
    onSuccess: (result) =>
      onDone(`Putting ${item.title} ${result.version} back on ${item.device_name}.`),
    onError: (error) => onDone(message(error, "The rollback failed.")),
  });
  // The last change was one of settings only.
  const settingsOnly = item.previous_version === item.version;
  return (
    <ConfirmDialog
      label="Roll back"
      title={
        settingsOnly
          ? `Put the earlier settings of ${item.title} back on ${item.device_name}?`
          : `Put ${item.title} ${item.previous_version} back on ${item.device_name}?`
      }
      busy={rollback.isPending}
      onConfirm={() => rollback.mutate()}
      onClose={onClose}
    >
      <p className="mt-1 text-muted-foreground">
        {settingsOnly
          ? `The version stays ${item.version}. The app gets the settings and passwords it had before the last change. Its data stays.`
          : "The device installs the earlier version again, with the settings and passwords it had then. Its data stays. An app that changed its data for the newer version may not read it any more."}
      </p>
    </ConfirmDialog>
  );
}
