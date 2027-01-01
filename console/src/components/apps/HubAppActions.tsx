import { useState } from "react";
import { useMutation } from "@tanstack/react-query";
import { createPortal } from "react-dom";

import { updateHubApp, type HubInstalledApp } from "@/api/hub";
import {
  HubRollbackDialog,
  HubSettingsSheet,
  HubUninstallDialog,
  message,
} from "@/components/hub/HubAppDialogs";
import { Menu, type MenuItem } from "@/components/ui/menu";

type Props = {
  token: string;
  organizationId: string;
  item: HubInstalledApp;
  /** Titles of the MeteorHub apps by slug. */
  titles: Record<string, string>;
  canInstall: boolean;
  canRollback: boolean;
  canUninstall: boolean;
  /** Shown after Update, before Settings. */
  extraItems?: MenuItem[];
  onDone: (notice?: string) => void;
};

/** The "..." menu of a MeteorHub app on its device: Update, ``extraItems``, Settings, Roll back, Uninstall. */
export function HubAppActions({
  token,
  organizationId,
  item,
  titles,
  canInstall,
  canRollback,
  canUninstall,
  extraItems = [],
  onDone,
}: Props) {
  const [open, setOpen] = useState<"settings" | "rollback" | "uninstall" | null>(null);
  const update = useMutation({
    mutationFn: () => updateHubApp(token, organizationId, item.device_id, item.app),
    onSuccess: () => onDone(`Updating ${item.title}.`),
    onError: (error) => onDone(message(error, "The update failed.")),
  });
  const done = (notice?: string) => {
    setOpen(null);
    onDone(notice);
  };

  const items: MenuItem[] = [];
  if (canInstall && item.latest_version !== item.version && !update.isPending) {
    items.push({ label: `Update to ${item.latest_version}`, onSelect: () => update.mutate() });
  }
  items.push(...extraItems);
  if (canInstall) items.push({ label: "Settings", onSelect: () => setOpen("settings") });
  if (canRollback && item.previous_version)
    items.push({ label: "Roll back", onSelect: () => setOpen("rollback") });
  if (canUninstall)
    items.push({ label: "Uninstall", destructive: true, onSelect: () => setOpen("uninstall") });
  const dialog = { token, organizationId, item, onClose: () => setOpen(null) };

  return (
    <>
      <Menu label={`More actions for ${item.title}`} items={items} />
      {/* On the page itself: inside the blurred card they would cover only the card. */}
      {createPortal(
        <>
          {open === "settings" && (
            <HubSettingsSheet {...dialog} titles={titles} onClose={() => done()} />
          )}
          {open === "rollback" && <HubRollbackDialog {...dialog} onDone={done} />}
          {open === "uninstall" && <HubUninstallDialog {...dialog} titles={titles} onDone={done} />}
        </>,
        document.body,
      )}
    </>
  );
}
