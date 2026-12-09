import { describe, expect, it } from "vitest";

import type { Deployment } from "@/api/fleet";
import { availableActions } from "@/components/deployments/deploymentActionRules";

function deployment(overrides: Partial<Deployment>): Deployment {
  return {
    id: "dep-1",
    status: "completed",
    rollout: { strategy: "immediate" },
    counts: {
      pending: 0,
      queued: 0,
      updating: 0,
      succeeded: 2,
      failed: 0,
      cancelled: 0,
      skipped: 0,
      timed_out: 0,
      total: 2,
    },
    ...overrides,
  } as Deployment;
}

const actions = (overrides: Partial<Deployment>) =>
  [...availableActions(deployment(overrides))].sort();

describe("availableActions", () => {
  it("offers what each state allows", () => {
    expect(actions({})).toEqual(["rollback"]);
    expect(actions({ status: "in_progress" })).toEqual(["cancel"]);
    expect(actions({ status: "in_progress", rollout: { strategy: "phased" } })).toEqual([
      "cancel",
      "pause",
    ]);
    expect(actions({ status: "paused", rollout: { strategy: "phased" } })).toEqual([
      "cancel",
      "resume",
      "rollback",
    ]);
    const failed = { ...deployment({}).counts, failed: 1 };
    expect(actions({ status: "failed", counts: failed })).toEqual(["retry", "rollback"]);
  });

  it("offers no retry, resume or second rollback once rolled back", () => {
    const failed = { ...deployment({}).counts, failed: 1 };
    expect(actions({ status: "failed", counts: failed, rolled_back: true })).toEqual([]);
    expect(actions({ status: "paused", rolled_back: true })).toEqual(["cancel"]);
  });

  it("offers no rollback for a first install (version 1)", () => {
    expect(actions({ has_previous: false })).toEqual([]);
    const failed = { ...deployment({}).counts, failed: 1 };
    expect(actions({ status: "failed", counts: failed, has_previous: false })).toEqual(["retry"]);
    expect(actions({ has_previous: true })).toEqual(["rollback"]);
  });

  it("offers Uninstall for a finished native Deploy, and nothing that writes it again after", () => {
    expect(actions({ provider: "native" })).toEqual(["rollback", "uninstall"]);
    expect(actions({ provider: "native", status: "in_progress" })).toEqual(["cancel"]);
    expect(actions({ provider: "native", status: "paused" })).toEqual([
      "cancel",
      "resume",
      "rollback",
    ]);
    expect(actions({ provider: "mender" })).toEqual(["rollback"]);
    // A device always runs an OS: an OS update is rolled back, never uninstalled.
    expect(actions({ provider: "native", kind: "os_update" })).toEqual(["rollback"]);
    const failed = { ...deployment({}).counts, failed: 1 };
    // Uninstall again for devices whose uninstall failed; no rollback or retry.
    expect(
      actions({
        provider: "native",
        status: "failed",
        counts: failed,
        uninstalled_at: "2026-12-02T10:00:00Z",
      }),
    ).toEqual(["uninstall"]);
  });
});
