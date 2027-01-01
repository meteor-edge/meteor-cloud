import { useState } from "react";
import { useMutation } from "@tanstack/react-query";
import { createPortal } from "react-dom";

import { rollbackDeployment, uninstallDeployment, type DeviceSoftware } from "@/api/fleet";
import { ApiError } from "@/api/http";
import { deployPath, isRemovedKind } from "@/components/deployments/deployLinks";
import { RollbackDialog, UninstallDialog } from "@/components/deployments/DeploymentDialogs";
import { Menu, type MenuItem } from "@/components/ui/menu";

type Props = {
  token: string;
  organizationId: string;
  row: DeviceSoftware;
  canDeploy: boolean;
  canRollback: boolean;
  canUninstall: boolean;
  /** Shown first in the menu. */
  extraItems?: MenuItem[];
  onDone: (notice: string) => void;
};

/** The "..." menu of an own app on this device: ``extraItems``, then Settings, Roll back and Uninstall. */
export function DeployedAppActions({
  token,
  organizationId,
  row,
  canDeploy,
  canRollback,
  canUninstall,
  extraItems = [],
  onDone,
}: Props) {
  const [asking, setAsking] = useState<"rollback" | "uninstall" | null>(null);
  const close = () => {
    setAsking(null);
    rollback.reset();
    uninstall.reset();
  };
  // An uninstall that failed leaves no desired Deploy: it runs again for the one it was ordered for.
  const deploymentId =
    row.uninstall_deployment_id ?? row.desired_deployment_id ?? row.installed_deployment_id;
  const rollback = useMutation({
    mutationFn: () =>
      rollbackDeployment(token, organizationId, row.desired_deployment_id!, row.device_id),
    onSuccess: () => {
      setAsking(null);
      onDone(`Rolling ${row.workload_key} back.`);
    },
  });
  const uninstall = useMutation({
    mutationFn: ({ deleteData, deviceIds }: { deleteData: boolean; deviceIds: string[] }) =>
      uninstallDeployment(
        token,
        organizationId,
        deploymentId!,
        deleteData,
        deviceIds,
        row.device_id,
      ),
    onSuccess: () => {
      setAsking(null);
      onDone(`Uninstalling ${row.workload_key}.`);
    },
  });

  if (!deploymentId || row.sync_status === "uninstalling") {
    return <Menu label={`More actions for ${row.workload_key}`} items={extraItems} />;
  }
  const deployment = { id: deploymentId, kind: row.kind };
  const error = (value: unknown, fallback: string) =>
    value ? (value instanceof ApiError ? value.message : fallback) : null;

  const items: MenuItem[] = [...extraItems];
  if (canDeploy && row.desired && row.kind !== "os_update" && !isRemovedKind(row.kind)) {
    items.push({
      label: "Settings",
      to: deployPath(organizationId, {
        artifactId: row.desired.artifact_id,
        deviceId: row.device_id,
        from: row.desired.deployment_id,
      }),
    });
  }
  if (canRollback && row.desired_deployment_id && row.has_previous) {
    items.push({ label: "Roll back", onSelect: () => setAsking("rollback") });
  }
  // A device always runs an OS: it is rolled back or replaced, never uninstalled.
  if (canUninstall && row.kind !== "os_update") {
    items.push({
      label: "Uninstall",
      destructive: true,
      onSelect: () => setAsking("uninstall"),
    });
  }

  return (
    <>
      <Menu label={`More actions for ${row.workload_key}`} items={items} />
      {/* On the page itself: inside the blurred card they would cover only the card. */}
      {asking === "rollback" &&
        createPortal(
          <RollbackDialog
            token={token}
            organizationId={organizationId}
            deployment={deployment}
            deviceId={row.device_id}
            label={row.workload_key}
            busy={rollback.isPending}
            error={error(rollback.error, "Could not roll back.")}
            onConfirm={() => rollback.mutate()}
            onClose={close}
          />,
          document.body,
        )}
      {asking === "uninstall" &&
        createPortal(
          <UninstallDialog
            token={token}
            organizationId={organizationId}
            deployment={deployment}
            deviceId={row.device_id}
            label={row.workload_key}
            busy={uninstall.isPending}
            error={error(uninstall.error, "Could not uninstall.")}
            onConfirm={(deleteData, deviceIds) => uninstall.mutate({ deleteData, deviceIds })}
            onClose={close}
          />,
          document.body,
        )}
    </>
  );
}
