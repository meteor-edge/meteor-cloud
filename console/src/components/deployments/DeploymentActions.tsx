import { useEffect, useRef, useState, type KeyboardEvent } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";

import {
  cancelDeployment,
  pauseDeployment,
  previewRollback,
  previewUninstall,
  resumeDeployment,
  retryFailedDeployment,
  rollbackDeployment,
  uninstallDeployment,
  type Deployment,
  type RollbackResponse,
} from "@/api/fleet";
import { ApiError } from "@/api/http";
import { availableActions, type Action } from "@/components/deployments/deploymentActionRules";
import { Button } from "@/components/ui/button";
import { Loading } from "@/components/ui/loading";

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

function UninstallDialog({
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
  onConfirm: (deleteData: boolean, deviceIds: string[]) => void;
  onClose: () => void;
}) {
  const [deleteData, setDeleteData] = useState(false);
  const previewQuery = useQuery({
    queryKey: ["uninstall-preview", organizationId, deployment.id, token],
    queryFn: () => previewUninstall(token, organizationId, deployment.id),
    retry: false,
  });
  const preview = previewQuery.data;
  const count = preview?.devices.length ?? 0;
  const containers = deployment.kind !== "systemd";
  const dialog = useRef<HTMLDivElement>(null);
  const keep = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    // The safe choice takes focus; the opener gets it back on close.
    const opener = document.activeElement as HTMLElement | null;
    keep.current?.focus();
    return () => opener?.focus?.();
  }, []);
  function onKeyDown(event: KeyboardEvent<HTMLDivElement>) {
    if (event.key === "Escape" && !busy) {
      event.stopPropagation();
      onClose();
      return;
    }
    if (event.key !== "Tab" || !dialog.current) return;
    // Keep Tab inside the dialog.
    const focusable = Array.from(
      dialog.current.querySelectorAll<HTMLElement>(
        "button:not([disabled]), input:not([disabled]), a[href], [tabindex]:not([tabindex='-1'])",
      ),
    );
    if (focusable.length === 0) return;
    const first = focusable[0];
    const last = focusable[focusable.length - 1];
    if (event.shiftKey && document.activeElement === first) {
      event.preventDefault();
      last.focus();
    } else if (!event.shiftKey && document.activeElement === last) {
      event.preventDefault();
      first.focus();
    }
  }
  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4"
      onKeyDown={onKeyDown}
    >
      <div
        ref={dialog}
        role="dialog"
        aria-modal="true"
        aria-labelledby="uninstall-title"
        className="max-h-[90vh] w-full max-w-lg space-y-4 overflow-y-auto rounded-lg border border-border bg-card p-6 text-left shadow-lg"
      >
        <h2 id="uninstall-title" className="text-lg font-semibold">
          Uninstall {label || "this deployment"}?
        </h2>
        <p className="text-sm text-muted-foreground">
          {containers
            ? "Each device stops the software and removes its containers, the images no other container uses, and its files."
            : "Each device stops the service and removes its systemd unit."}{" "}
          Devices that are offline do it when they come back. Deploy again to reinstall.
        </p>
        {previewQuery.isLoading && <Loading size="sm" label="Checking…" />}
        {previewQuery.isError && (
          <p className="text-sm text-destructive">Could not check which devices run it.</p>
        )}
        {preview && (
          <div className="space-y-2 text-sm">
            {count > 0 && (
              <p>
                <strong>
                  {count} device{count === 1 ? "" : "s"}
                </strong>
                : {preview.devices.map((item) => item.device_name).join(", ")}.
              </p>
            )}
            {preview.skipped.length > 0 && (
              <ul className="space-y-1 text-muted-foreground">
                {preview.skipped.map((item) => (
                  <li key={item.device_id}>
                    Left as is: {item.device_name}. {item.reason}
                  </li>
                ))}
              </ul>
            )}
            {preview.blocked_reason && <p className="text-destructive">{preview.blocked_reason}</p>}
          </div>
        )}
        {containers && (
          <label className="flex items-start gap-2 text-sm">
            <input
              type="checkbox"
              className="mt-0.5"
              checked={deleteData}
              onChange={(event) => setDeleteData(event.target.checked)}
            />
            <span>
              Also delete its data (Docker volumes, such as a database).{" "}
              <span className="text-destructive">This cannot be undone.</span>
            </span>
          </label>
        )}
        {error && <p className="text-sm text-destructive">{error}</p>}
        <div className="flex justify-end gap-2">
          <Button ref={keep} type="button" variant="outline" onClick={onClose} disabled={busy}>
            Keep it
          </Button>
          <Button
            type="button"
            variant="outline"
            className="border-destructive text-destructive hover:bg-destructive/10"
            disabled={busy || !preview || Boolean(preview.blocked_code) || count === 0}
            onClick={() =>
              onConfirm(
                deleteData,
                (preview?.devices ?? []).map((item) => item.device_id),
              )
            }
          >
            {busy ? "Uninstalling…" : `Uninstall from ${count} device${count === 1 ? "" : "s"}`}
          </Button>
        </div>
      </div>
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
        {previewQuery.isLoading && <Loading size="sm" label="Checking…" />}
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
