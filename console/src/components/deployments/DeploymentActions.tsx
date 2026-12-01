import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";

import {
  cancelDeployment,
  pauseDeployment,
  previewRollback,
  resumeDeployment,
  retryFailedDeployment,
  rollbackDeployment,
  type Deployment,
  type RollbackResponse,
} from "@/api/fleet";
import { ApiError } from "@/api/http";
import { availableActions, type Action } from "@/components/deployments/deploymentActionRules";
import { Button } from "@/components/ui/button";

type Props = {
  token: string;
  organizationId: string;
  deployment: Deployment;
  /** deployment.create / deployment.cancel: retry, pause, resume, cancel. */
  canManage: boolean;
  /** deployment.rollback. */
  canRollback: boolean;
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
};

/** Retry failed, Rollback, Pause / Resume and Cancel for one Deploy, as its state allows. */
export function DeploymentActions({
  token,
  organizationId,
  deployment,
  canManage,
  canRollback,
  compact = false,
  onRolledBack,
}: Props) {
  const queryClient = useQueryClient();
  const [busy, setBusy] = useState<Action | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [confirmRollback, setConfirmRollback] = useState(false);
  const available = availableActions(deployment);
  const allowed = (action: Action) =>
    available.has(action) && (action === "rollback" ? canRollback : canManage);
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
    if (action === "cancel" && !window.confirm(`Cancel ${label || "this deployment"}?`)) return;
    if (action === "retry" && !window.confirm("Retry failed devices?")) return;
    setBusy(action);
    setError(null);
    try {
      const call = {
        cancel: cancelDeployment,
        pause: pauseDeployment,
        resume: resumeDeployment,
        retry: retryFailedDeployment,
      }[action];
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

  const shown = (["retry", "rollback", "pause", "resume", "cancel"] as const).filter(allowed);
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
            className={compact ? "h-7 px-2 text-xs" : undefined}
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
    </div>
  );
}

function RollbackDialog({
  token,
  organizationId,
  deployment,
  label,
  busy,
  error,
  onConfirm,
  onClose,
}: {
  token: string;
  organizationId: string;
  deployment: Deployment;
  label: string;
  busy: boolean;
  error: string | null;
  onConfirm: () => void;
  onClose: () => void;
}) {
  const previewQuery = useQuery({
    queryKey: ["rollback-preview", organizationId, deployment.id, token],
    queryFn: () => previewRollback(token, organizationId, deployment.id),
    retry: false,
  });
  const preview = previewQuery.data;
  const deviceCount = preview?.groups.reduce((sum, group) => sum + group.device_ids.length, 0) ?? 0;
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4">
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="rollback-title"
        className="w-full max-w-lg space-y-4 rounded-lg border border-border bg-card p-6 text-left shadow-lg"
      >
        <h2 id="rollback-title" className="text-lg font-semibold">
          Roll back {label || "this deployment"}?
        </h2>
        {previewQuery.isLoading && <p className="text-sm text-muted-foreground">Checking…</p>}
        {previewQuery.isError && (
          <p className="text-sm text-destructive">
            Could not check where devices would go back to.
          </p>
        )}
        {preview && (
          <div className="space-y-2 text-sm">
            {preview.groups.map((group) => (
              <p key={group.previous_deployment_id}>
                <strong>
                  {group.device_ids.length} device{group.device_ids.length === 1 ? "" : "s"}
                </strong>{" "}
                go back to{" "}
                <strong>
                  {group.artifact
                    ? `${group.artifact.name} ${group.artifact.version}`
                    : "their previous Deploy"}
                </strong>{" "}
                with the settings they had: {group.device_names.join(", ")}.
              </p>
            ))}
            {deployment.kind === "os_update" && preview.groups.length > 0 && (
              <p className="text-muted-foreground">
                Each device installs that OS and reboots into it, then checks and keeps it like
                any OS update.
              </p>
            )}
            {preview.skipped.length > 0 && (
              <p className="text-muted-foreground">
                Left as is: {preview.skipped.map((item) => item.device_name).join(", ")}.{" "}
                {preview.skipped[0].reason}
              </p>
            )}
            {preview.blocked_reason && <p className="text-destructive">{preview.blocked_reason}</p>}
          </div>
        )}
        {error && <p className="text-sm text-destructive">{error}</p>}
        <div className="flex justify-end gap-2">
          <Button type="button" variant="outline" onClick={onClose} disabled={busy}>
            Keep it
          </Button>
          <Button
            type="button"
            disabled={busy || !preview || Boolean(preview.blocked_code) || deviceCount === 0}
            onClick={onConfirm}
          >
            {busy
              ? "Rolling back…"
              : `Roll back ${deviceCount} device${deviceCount === 1 ? "" : "s"}`}
          </Button>
        </div>
      </div>
    </div>
  );
}
