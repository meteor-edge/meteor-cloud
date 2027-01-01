import { useEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link, useLocation, useNavigate, useParams } from "react-router-dom";

import {
  getDeployment,
  type Deployment,
  type DeploymentDevice,
  type RollbackResponse,
} from "@/api/fleet";
import { getMyAccess } from "@/api/access";
import { getOrganization } from "@/api/organizations";
import { useAuth } from "@/auth/AuthContext";
import { AvailabilityBadge, HealthBadge } from "@/components/fleet/StatusBadge";
import { DeploymentActions } from "@/components/deployments/DeploymentActions";
import { Button } from "@/components/ui/button";
import { RefreshButton } from "@/components/ui/refresh-button";
import { useRefreshAction } from "@/components/ui/use-refresh-action";
import { LIVE_POLL_MS, LIVE_STATUSES } from "@/components/deployments/liveStatus";
import {
  deployedArtifactLabel,
  deployedArtifactPath,
  isRemovedKind,
} from "@/components/deployments/deployLinks";
import { LoadingRow } from "@/components/ui/loading";
import {
  canManageDeployments,
  canRollbackDeployments,
  canUninstallDeployments,
  canViewDeviceLogs,
} from "@/lib/permissions";

const STATUS_LABELS: Record<string, string> = {
  in_progress: "In progress",
  completed: "Completed",
  cancelled: "Cancelled",
  failed: "Failed",
  paused: "Paused",
  pending: "Pending",
  queued: "Queued",
  updating: "Installing",
  succeeded: "Succeeded",
  skipped: "Skipped",
  timed_out: "Timed out",
};

const PAUSE_REASONS: Record<string, string> = {
  failure_threshold: "failure threshold reached",
  manual: "paused by an operator",
};

/** Open Deploys keep polling at about the heartbeat rate. */

const UNINSTALL_LABELS: Record<string, string> = {
  pending: "Uninstall waiting for device",
  sent: "Uninstalling",
  done: "Uninstalled",
  failed: "Uninstall failed",
};

function uninstalling(rows: DeploymentDevice[] | null | undefined): boolean {
  return (rows ?? []).some(
    (row) => row.uninstall_state === "pending" || row.uninstall_state === "sent",
  );
}

/** A first install that went wrong: Rollback has nothing to go back to, so point at Uninstall. */
function firstInstallFailed(deployment: Deployment): boolean {
  if (deployment.has_previous !== false || deployment.uninstalled_at || deployment.rolled_back) {
    return false;
  }
  return deployment.counts.failed + deployment.counts.timed_out > 0;
}

/** The heading follows the devices: "uninstalled" only once every one of them reported done. */
function uninstallLabel(deployment: Deployment): string {
  if (!deployment.uninstalled_at) return "";
  const states = (deployment.devices ?? []).map((row) => row.uninstall_state).filter(Boolean);
  if (states.includes("failed")) return " · uninstall failed";
  if (uninstalling(deployment.devices)) return " · uninstalling";
  return " · uninstalled";
}

function deviceStatusLabel(row: DeploymentDevice): string {
  if (row.uninstall_state) return UNINSTALL_LABELS[row.uninstall_state] ?? row.uninstall_state;
  if (
    row.status === "pending" &&
    row.activated_at &&
    (!row.device_last_seen_at ||
      new Date(row.device_last_seen_at).getTime() < new Date(row.activated_at).getTime())
  ) {
    return "Waiting for device";
  }
  return STATUS_LABELS[row.status] ?? row.status;
}

/** Cumulative phase sizes, as the control plane computes them (percent rounds up, min 1). */
function phaseSizes(total: number, phases: { count?: number | null; percent?: number | null }[]) {
  let previous = 0;
  return phases.map((phase) => {
    const raw = phase.count ?? Math.max(1, Math.ceil((total * (phase.percent ?? 0)) / 100));
    previous = Math.min(total, Math.max(raw, previous));
    return previous;
  });
}

function formatDuration(ms: number): string {
  const minutes = Math.max(1, Math.ceil(ms / 60000));
  if (minutes < 60) {
    return `${minutes} min`;
  }
  const hours = Math.floor(minutes / 60);
  const rest = minutes % 60;
  return rest ? `${hours} h ${rest} min` : `${hours} h`;
}

/** "Phase N of M" plus the soak time left before the next phase, for phased Deploys. */
function phaseSummary(deployment: Deployment, now: number): string | null {
  const phases = deployment.rollout.phases;
  const state = deployment.rollout.state;
  if (deployment.rollout.strategy !== "phased" || !phases?.length || state?.current_phase == null) {
    return null;
  }
  const parts = [`Phase ${state.current_phase + 1} of ${phases.length}`];
  const activated = (deployment.devices ?? []).filter((row) => row.activated_at).length;
  const sizes = phaseSizes(deployment.counts.total - deployment.counts.skipped, phases);
  const next = sizes.findIndex((size, index) => index > state.current_phase! && size > activated);
  const delay = next >= 0 ? (phases[next].delay_seconds ?? 0) : 0;
  if (deployment.status === "in_progress" && state.phase_completed_at && delay > 0) {
    const left = new Date(state.phase_completed_at).getTime() + delay * 1000 - now;
    if (left > 0) {
      parts.push(`next phase in ${formatDuration(left)}`);
    }
  }
  return parts.join(" · ");
}

type RollbackNotice = {
  others: { id: string; label: string }[];
  skipped: string[];
  /** The server's reason for the skipped devices (the same for all of them). */
  skippedReason?: string;
  failed: string[];
};

export function DeploymentDetailPage() {
  const { organizationId = "", deploymentId = "" } = useParams();
  const { token } = useAuth();
  const location = useLocation();
  // Set by onRolledBack when the rollback split into several Deploys or skipped devices.
  const rollbackNotice = (location.state as { rollbackNotice?: RollbackNotice } | null)
    ?.rollbackNotice;
  const navigate = useNavigate();
  // Polls with unchanged data do not re-render, so the countdown keeps its own clock.
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 30000);
    return () => window.clearInterval(timer);
  }, []);

  const orgQuery = useQuery({
    queryKey: ["organization", organizationId, token],
    queryFn: () => getOrganization(token!, organizationId),
    enabled: Boolean(token && organizationId),
  });

  const accessQuery = useQuery({
    queryKey: ["my-access", token],
    queryFn: () => getMyAccess(token!),
    enabled: Boolean(token),
    retry: false,
  });

  const detailQuery = useQuery({
    queryKey: ["deployment", organizationId, deploymentId, token],
    queryFn: () => getDeployment(token!, organizationId, deploymentId),
    enabled: Boolean(token && organizationId && deploymentId),
    // Health and URLs keep changing after install finishes, so keep polling at about the heartbeat rate.
    refetchInterval: (query) =>
      LIVE_STATUSES.has(query.state.data?.status ?? "") || uninstalling(query.state.data?.devices)
        ? LIVE_POLL_MS
        : 30000,
    refetchOnWindowFocus: true,
  });

  const canManage = canManageDeployments(orgQuery.data?.current_user_role);
  const canRollback = canRollbackDeployments(orgQuery.data?.current_user_role);
  const canUninstall = canUninstallDeployments(orgQuery.data?.current_user_role);
  // Effective permissions cover custom roles; the role check is the fallback (same as device page).
  const orgAccess = accessQuery.data?.organizations.find(
    (entry) => entry.organization_id === organizationId,
  );
  const canLogs = orgAccess
    ? orgAccess.permissions.includes("device.logs")
    : canViewDeviceLogs(orgQuery.data?.current_user_role);
  const deployment = detailQuery.data;
  const { refreshing, refresh } = useRefreshAction(() => detailQuery.refetch());
  const artifactLabel = deployment ? deployedArtifactLabel(deployment) : undefined;
  const rows = deployment?.devices ?? [];
  const healthyCount = rows.filter((row) => row.health === "healthy").length;
  const urlCount = rows.filter((row) => row.endpoint_availability !== null).length;
  const urlReadyCount = rows.filter((row) => row.endpoint_availability === "ready").length;
  const pausedReason = deployment?.rollout.state?.paused_reason;
  const phaseLine = deployment ? phaseSummary(deployment, now) : null;

  function onRolledBack(result: RollbackResponse) {
    const [first, ...others] = result.deployments;
    const notice: RollbackNotice = {
      others: others.map((item) => ({ id: item.id, label: deployedArtifactLabel(item) })),
      skipped: result.skipped.map((item) => item.device_name),
      skippedReason: result.skipped[0]?.reason,
      failed: (result.failed ?? []).map(
        (item) =>
          `${item.device_ids.length} device${item.device_ids.length === 1 ? "" : "s"} (${item.message})`,
      ),
    };
    navigate(`/organizations/${organizationId}/deployments/${first.id}`, {
      state: { rollbackNotice: notice },
    });
  }

  return (
    <section className="mx-auto max-w-6xl space-y-6">
      <div>
        <Link
          to={`/organizations/${organizationId}/deployments`}
          className="text-sm text-link hover:underline"
        >
          ← Deployments
        </Link>
        <div className="mt-3 flex flex-wrap items-start justify-between gap-3">
          <div>
            <h1 className="text-3xl font-semibold tracking-tight">
              {deployment?.name || artifactLabel || "Deployment"}
            </h1>
            <p className="mt-2 text-muted-foreground">
              {deployment?.artifact ? (
                <Link
                  to={deployedArtifactPath(organizationId, deployment.artifact)}
                  className="text-link hover:underline"
                >
                  {artifactLabel}
                </Link>
              ) : (
                artifactLabel
              )}
              {deployment ? ` · ${STATUS_LABELS[deployment.status] ?? deployment.status}` : ""}
              {deployment ? uninstallLabel(deployment) : ""}
              {deployment?.status === "paused" && pausedReason
                ? ` (${PAUSE_REASONS[pausedReason] ?? pausedReason})`
                : ""}
              {deployment?.rollback_of_deployment_id ? " · rollback" : ""}
            </p>
          </div>
          <div className="flex flex-wrap items-start gap-2">
            <RefreshButton
              label="Refresh deployment"
              spinning={refreshing}
              onClick={() => void refresh()}
            />
            {deployment && token && (
              <>
                {canManage && !isRemovedKind(deployment.kind) && (
                  <Button variant="outline" asChild>
                    <Link
                      to={`/organizations/${organizationId}/deployments?deploy=1&from=${deployment.id}`}
                      title="Same version, settings, secrets and targets; change any of them before deploying"
                    >
                      Deploy again
                    </Link>
                  </Button>
                )}
                <DeploymentActions
                  token={token}
                  organizationId={organizationId}
                  deployment={deployment}
                  canManage={canManage}
                  canRollback={canRollback}
                  canUninstall={canUninstall}
                  onRolledBack={onRolledBack}
                />
              </>
            )}
          </div>
        </div>
      </div>

      {deployment && firstInstallFailed(deployment) && (
        <div className="rounded-md border border-border bg-muted/40 px-4 py-3 text-sm">
          <p>
            No earlier version of this app worked on these devices, so there is nothing to roll back
            to.{" "}
            {canUninstall
              ? LIVE_STATUSES.has(deployment.status)
                ? "To remove it, cancel the deployment, then use Uninstall."
                : deployment.kind === "systemd"
                  ? "Uninstall removes it from the devices for good: systemd services can no longer be deployed. Move the program into a container to deploy it again."
                  : "Uninstall removes it from the devices; then fix it and deploy again."
              : "An administrator can uninstall it from the devices."}
          </p>
        </div>
      )}

      {rollbackNotice &&
        (rollbackNotice.others.length > 0 ||
          rollbackNotice.skipped.length > 0 ||
          rollbackNotice.failed.length > 0) && (
          <div className="space-y-1 rounded-md border border-border bg-muted/40 px-3 py-2 text-sm">
            <p>Rollback started. Each device goes back to the version it had before.</p>
            {rollbackNotice.others.length > 0 && (
              <p>
                Devices with a different previous version got their own rollback:{" "}
                {rollbackNotice.others.map((item, index) => (
                  <span key={item.id}>
                    {index > 0 ? ", " : ""}
                    <Link
                      to={`/organizations/${organizationId}/deployments/${item.id}`}
                      className="text-link hover:underline"
                    >
                      {item.label}
                    </Link>
                  </span>
                ))}
                .
              </p>
            )}
            {rollbackNotice.skipped.length > 0 && (
              <p className="text-muted-foreground">
                Left as is: {rollbackNotice.skipped.join(", ")}.{" "}
                {rollbackNotice.skippedReason ?? "This Deploy was their first install."}
              </p>
            )}
            {rollbackNotice.failed.length > 0 && (
              <p className="text-destructive">
                Could not start the rollback for {rollbackNotice.failed.join("; ")}. Those devices
                were not rolled back.
              </p>
            )}
          </div>
        )}
      {detailQuery.isError && (
        <p className="text-sm text-destructive">Could not load this deployment.</p>
      )}

      {phaseLine && <p className="text-sm font-medium">{phaseLine}</p>}

      {deployment && (
        <p className="text-sm text-muted-foreground">
          {deployment.counts.succeeded}/{deployment.counts.total} installed · {healthyCount} healthy
          {urlCount > 0 ? ` · ${urlReadyCount} URL ready` : ""}
          {deployment.counts.pending > 0 ? ` · ${deployment.counts.pending} pending` : ""}
          {deployment.counts.queued > 0 ? ` · ${deployment.counts.queued} queued` : ""}
          {deployment.counts.updating > 0 ? ` · ${deployment.counts.updating} updating` : ""}
          {deployment.counts.failed > 0 ? ` · ${deployment.counts.failed} failed` : ""}
          {deployment.counts.timed_out > 0 ? ` · ${deployment.counts.timed_out} timed out` : ""}
          {deployment.counts.cancelled > 0 ? ` · ${deployment.counts.cancelled} cancelled` : ""}
          {deployment.counts.skipped > 0 ? ` · ${deployment.counts.skipped} skipped` : ""}
        </p>
      )}

      <div className="overflow-x-auto rounded-md border border-border">
        <table className="w-full min-w-[760px] text-left text-sm">
          <thead className="border-b border-border bg-muted/40 text-muted-foreground">
            <tr>
              <th className="px-4 py-3 font-medium">Device</th>
              <th className="px-4 py-3 font-medium">Install</th>
              <th className="px-4 py-3 font-medium">Health</th>
              <th className="px-4 py-3 font-medium">URL</th>
              <th className="px-4 py-3 font-medium">Details</th>
              <th className="px-4 py-3 font-medium">Updated</th>
            </tr>
          </thead>
          <tbody>
            {detailQuery.isLoading && <LoadingRow colSpan={6} label="Loading deployment…" />}
            {rows.map((row) => (
              <tr key={row.id} className="border-b border-border last:border-0">
                <td className="px-4 py-3">
                  <Link
                    to={`/organizations/${organizationId}/devices/${row.device_id}`}
                    className="font-medium text-link hover:underline"
                  >
                    {row.device_name || row.device_id}
                  </Link>
                  {canLogs && deployment && (
                    <Link
                      to={`/organizations/${organizationId}/devices/${row.device_id}?${new URLSearchParams(
                        {
                          tab: "logs",
                          kind: deployment.kind,
                          workload: deployment.workload_key,
                        },
                      ).toString()}#device-logs`}
                      className="ml-2 text-xs text-link hover:underline"
                      aria-label={`Logs for ${row.device_name || row.device_id}`}
                    >
                      Logs
                    </Link>
                  )}
                </td>
                <td className="px-4 py-3">
                  {deviceStatusLabel(row)}
                  {row.status === "updating" && row.progress_percent != null
                    ? ` (${row.progress_percent}%)`
                    : ""}
                </td>
                <td className="px-4 py-3">
                  {row.health ? <HealthBadge status={row.health} /> : "—"}
                </td>
                <td className="px-4 py-3">
                  {row.endpoint_availability ? (
                    <AvailabilityBadge status={row.endpoint_availability} />
                  ) : (
                    "—"
                  )}
                </td>
                <td className="px-4 py-3 text-muted-foreground">
                  {(row.uninstall_state === "failed" && row.uninstall_error) ||
                    row.last_error ||
                    "—"}
                </td>
                <td className="px-4 py-3 text-muted-foreground">
                  {new Date(row.updated_at).toLocaleString()}
                </td>
              </tr>
            ))}
            {deployment && (deployment.devices?.length ?? 0) === 0 && (
              <tr>
                <td colSpan={6} className="px-4 py-8 text-center text-muted-foreground">
                  No devices on this deployment.
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
    </section>
  );
}
