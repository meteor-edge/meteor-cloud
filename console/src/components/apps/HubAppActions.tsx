import { useState } from "react";
import { useMutation } from "@tanstack/react-query";
import { createPortal } from "react-dom";
import { ArrowUpCircle } from "lucide-react";

import { updateHubApp, type HubInstalledApp } from "@/api/hub";
import {
  HubRollbackDialog,
  HubSettingsSheet,
  HubUninstallDialog,
  message,
} from "@/components/hub/HubAppDialogs";
import { Button } from "@/components/ui/button";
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
  onDone: (notice?: string) => void;
};

/** Update, Settings, Roll back and Uninstall of a MeteorHub app on its device. */
export function HubAppActions({
  token,
  organizationId,
  item,
  titles,
  canInstall,
  canRollback,
  canUninstall,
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
  if (canInstall) items.push({ label: "Settings", onSelect: () => setOpen("settings") });
  if (canRollback && item.previous_version)
    items.push({ label: "Roll back", onSelect: () => setOpen("rollback") });
  if (canUninstall)
    items.push({ label: "Uninstall", destructive: true, onSelect: () => setOpen("uninstall") });
  const dialog = { token, organizationId, item, onClose: () => setOpen(null) };

  return (
    <>
      {canInstall && item.latest_version !== item.version && (
        <Button
          size="sm"
          disabled={update.isPending}
          aria-label={`Update ${item.title} to ${item.latest_version}`}
          onClick={() => update.mutate()}
        >
          <ArrowUpCircle className="mr-1 h-3.5 w-3.5" />
          Update to {item.latest_version}
        </Button>
      )}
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
