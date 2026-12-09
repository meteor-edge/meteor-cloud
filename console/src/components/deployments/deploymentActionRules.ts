import type { Deployment } from "@/api/fleet";
import { LIVE_STATUSES } from "@/components/deployments/liveStatus";

export type Action = "cancel" | "pause" | "resume" | "retry" | "rollback" | "uninstall";

/** Which actions a Deploy offers now; the server refuses the others with 409. */
export function availableActions(deployment: Deployment): Set<Action> {
  const actions = new Set<Action>();
  const strategy = deployment.rollout.strategy;
  // After an Uninstall nothing writes this Deploy to devices again (the server refuses it too).
  const rolledBack = Boolean(deployment.rolled_back) || Boolean(deployment.uninstalled_at);
  if (deployment.counts.failed > 0 && !rolledBack) actions.add("retry");
  // A first install has nothing to go back to (has_previous is false); older servers omit it.
  const hasPrevious = deployment.has_previous ?? true;
  if (
    deployment.status !== "in_progress" &&
    !rolledBack &&
    hasPrevious &&
    deployment.counts.total > 0
  ) {
    actions.add("rollback");
  }
  if (deployment.status === "in_progress" && (strategy === "batched" || strategy === "phased")) {
    actions.add("pause");
  }
  if (deployment.status === "paused" && !rolledBack) actions.add("resume");
  if (LIVE_STATUSES.has(deployment.status)) actions.add("cancel");
  // Offered again after an Uninstall, for devices whose uninstall failed.
  if (
    !LIVE_STATUSES.has(deployment.status) &&
    deployment.provider === "native" &&
    // A device always runs an OS: an OS update is rolled back or replaced, never uninstalled.
    deployment.kind !== "os_update" &&
    deployment.counts.total > 0
  ) {
    actions.add("uninstall");
  }
  return actions;
}
