import { useState } from "react";
import { useQueryClient } from "@tanstack/react-query";

import {
  cancelDeployment,
  pauseDeployment,
  resumeDeployment,
  retryFailedDeployment,
  rollbackDeployment,
  uninstallDeployment,
  type Deployment,
  type RollbackResponse,
} from "@/api/fleet";
import { ApiError } from "@/api/http";
import { availableActions, type Action } from "@/components/deployments/deploymentActionRules";
import { RollbackDialog, UninstallDialog } from "@/components/deployments/DeploymentDialogs";
import { Button } from "@/components/ui/button";

type Props = {
  token: string;
  organizationId: string;
  deployment: Deployment;
  /** deployment.create / deployment.cancel: retry, pause, resume, cancel. */
  canManage: boolean;
  /** deployment.rollback. */
  canRollback: boolean;
  /** deployment.uninstall (owners and admins). */
  canUninstall?: boolean;
  /** Smaller buttons for table rows. */
  compact?: boolean;
  onRolledBack?: (result: RollbackResponse) => void;
};

const LABELS: Record<Action, [string, string]> = {
  retry: ["Retry failed", "Retrying…"],
  rollback: ["Rollback", "Rolling back…"],
  pause: ["Pause", "Pausing…"],
  resume: ["Resume", "Resuming…"],
  cancel: ["Cancel", "Cancelling…"],
  uninstall: ["Uninstall", "Uninstalling…"],
};

/** Retry failed, Rollback, Pause / Resume, Cancel and Uninstall for one Deploy, as its state allows. */
export function DeploymentActions({
  token,
  organizationId,
  deployment,
  canManage,
  canRollback,
  canUninstall = false,
  compact = false,
  onRolledBack,
}: Props) {
  const queryClient = useQueryClient();
  const [busy, setBusy] = useState<Action | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [confirmRollback, setConfirmRollback] = useState(false);
  const [confirmUninstall, setConfirmUninstall] = useState(false);
  const available = availableActions(deployment);
  const allowed = (action: Action) =>
    available.has(action) &&
    (action === "rollback" ? canRollback : action === "uninstall" ? canUninstall : canManage);
  const label =
    deployment.name ||
    `${deployment.artifact?.name ?? ""} ${deployment.artifact?.version ?? ""}`.trim();

  async function refresh() {
    await queryClient.invalidateQueries({
      queryKey: ["deployment", organizationId, deployment.id],
    });
    await queryClient.invalidateQueries({ queryKey: ["deployments", organizationId] });
  }

  async function run(action: Action) {
    if (action === "rollback") {
      setConfirmRollback(true);
      return;
    }
    if (action === "uninstall") {
      setConfirmUninstall(true);
      return;
    }
    if (action === "cancel" && !window.confirm(`Cancel ${label || "this deployment"}?`)) return;
    if (action === "retry" && !window.confirm("Retry failed devices?")) return;
    setBusy(action);
    setError(null);
    try {
      const calls = {
        cancel: cancelDeployment,
        pause: pauseDeployment,
        resume: resumeDeployment,
        retry: retryFailedDeployment,
      };
      const call = calls[action as keyof typeof calls];
      await call(token, organizationId, deployment.id);
      await refresh();
    } catch (err) {
      setError(
        err instanceof ApiError ? err.message : `Could not ${LABELS[action][0].toLowerCase()}.`,
      );
    } finally {
      setBusy(null);
    }
  }

  async function rollback() {
    setBusy("rollback");
    setError(null);
    try {
      const result = await rollbackDeployment(token, organizationId, deployment.id);
      setConfirmRollback(false);
      await refresh();
      onRolledBack?.(result);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not roll back the deployment.");
    } finally {
      setBusy(null);
    }
  }

  async function uninstall(deleteData: boolean, deviceIds: string[]) {
    setBusy("uninstall");
    setError(null);
    try {
      await uninstallDeployment(token, organizationId, deployment.id, deleteData, deviceIds);
      setConfirmUninstall(false);
      await refresh();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not uninstall the deployment.");
      // The devices may have changed since the preview: show the current list to confirm again.
      await queryClient.invalidateQueries({
        queryKey: ["uninstall-preview", organizationId, deployment.id],
      });
    } finally {
      setBusy(null);
    }
  }

  const shown = (["retry", "rollback", "pause", "resume", "cancel", "uninstall"] as const).filter(
    allowed,
  );
  if (shown.length === 0 && !error) return null;
  return (
    <div className={compact ? "space-y-1" : "space-y-2"}>
      <div className="flex flex-wrap gap-2">
        {shown.map((action) => (
          <Button
            key={action}
            type="button"
            variant="outline"
            size={compact ? "sm" : "default"}
            className={[
              compact ? "h-7 px-2 text-xs" : "",
              action === "uninstall" ? "text-destructive hover:text-destructive" : "",
            ]
              .join(" ")
              .trim()}
            disabled={busy !== null}
            aria-label={compact ? `${LABELS[action][0]} ${label}` : undefined}
            onClick={() => void run(action)}
          >
            {busy === action ? LABELS[action][1] : LABELS[action][0]}
          </Button>
        ))}
      </div>
      {error && <p className="text-xs text-destructive">{error}</p>}
      {confirmRollback && (
        <RollbackDialog
          token={token}
          organizationId={organizationId}
          deployment={deployment}
          label={label}
          busy={busy === "rollback"}
          error={error}
          onConfirm={() => void rollback()}
          onClose={() => {
            setConfirmRollback(false);
            setError(null);
          }}
        />
      )}
      {confirmUninstall && (
        <UninstallDialog
          token={token}
          organizationId={organizationId}
          deployment={deployment}
          label={label}
          busy={busy === "uninstall"}
          error={error}
          onConfirm={(deleteData, deviceIds) => void uninstall(deleteData, deviceIds)}
          onClose={() => {
            setConfirmUninstall(false);
            setError(null);
          }}
        />
      )}
    </div>
  );
}
