import { useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";

import { redeployApp, type DeployedApp } from "@/api/fleet";
import { ApiError } from "@/api/http";
import { RunAppSheet } from "@/components/apps/RunAppSheet";
import { Button } from "@/components/ui/button";

type AppActionsProps = {
  token: string;
  organizationId: string;
  deviceId: string;
  app: DeployedApp;
  /** False when the row already offers an update (a newer artifact): one Update button per row. */
  offerImageUpdates?: boolean;
};

/** Edit and, when the registry has one, a newer image for one app row. */
export function AppActions({
  token,
  organizationId,
  deviceId,
  app,
  offerImageUpdates = true,
}: AppActionsProps) {
  const queryClient = useQueryClient();
  const [editing, setEditing] = useState(false);
  const update = useMutation({
    mutationFn: (image?: string) =>
      redeployApp(token, organizationId, deviceId, app.workload_key, image ? { image } : {}),
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: ["deployed-apps", organizationId] });
      await queryClient.invalidateQueries({ queryKey: ["device-software", organizationId] });
    },
  });
  return (
    <>
      {offerImageUpdates && app.tag_moved && (
        <Button
          size="sm"
          disabled={update.isPending}
          aria-label={`Update ${app.tag}`}
          title={`A new image was pushed as ${app.repository}:${app.tag}`}
          onClick={() => update.mutate(undefined)}
        >
          Update
        </Button>
      )}
      {offerImageUpdates && app.newer_tag && (
        <Button
          size="sm"
          disabled={update.isPending}
          onClick={() => update.mutate(`${app.repository}:${app.newer_tag}`)}
        >
          Update to {app.newer_tag}
        </Button>
      )}
      <Button
        size="sm"
        variant="secondary"
        aria-label={`Edit ${app.workload_key}`}
        onClick={() => setEditing(true)}
      >
        Edit
      </Button>
      {update.isError && (
        <p role="alert" className="basis-full text-right text-xs text-destructive">
          {update.error instanceof ApiError ? update.error.message : "Could not update the app."}
        </p>
      )}
      {editing && (
        <RunAppSheet
          token={token}
          organizationId={organizationId}
          deviceId={deviceId}
          app={app}
          canPublish={false}
          onClose={() => setEditing(false)}
        />
      )}
    </>
  );
}
