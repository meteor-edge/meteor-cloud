import type { Deployment } from "@/api/fleet";
import { LIVE_STATUSES } from "@/components/deployments/liveStatus";

export type Action = "cancel" | "pause" | "resume" | "retry" | "rollback";

/** Which actions a Deploy offers now; the server refuses the others with 409. */
export function availableActions(deployment: Deployment): Set<Action> {
  const actions = new Set<Action>();
  const strategy = deployment.rollout.strategy;
  const rolledBack = Boolean(deployment.rolled_back);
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
  return actions;
}
