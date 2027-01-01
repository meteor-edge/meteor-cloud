import { describe, expect, it } from "vitest";

import type { HubInstalledApp } from "@/api/hub";
import { installState, isInstalling } from "@/components/hub/installState";

const NOW = Date.parse("2026-12-24T12:00:00Z");
const ago = (seconds: number) => new Date(NOW - seconds * 1000).toISOString();

function state(item: Partial<HubInstalledApp>) {
  return installState(
    {
      sync_status: "updating",
      health: "unknown",
      ordered_at: ago(60),
      device_online: true,
      ...item,
    } as HubInstalledApp,
    NOW,
  );
}

describe("installState", () => {
  it.each([
    [{ sync_status: "pending" }, "Queued"],
    [{ phase: "downloading" }, "Downloading and starting"],
    [{ phase: "installing" }, "Downloading and starting"],
    [{ phase: null }, "Downloading and starting"],
    [{ phase: "verifying" }, "Starting"],
    [{ phase: "verifying", health: "healthy" }, "Running"],
    [{ sync_status: "in_sync", health: "healthy" }, "Running"],
    [{ sync_status: "in_sync", health: "unhealthy" }, "Not healthy"],
    [{ sync_status: "in_sync", health: "unknown" }, "Starting"],
    [{ sync_status: "failed" }, "Failed"],
    [{ device_online: false }, "Waiting for the device"],
    [{ sync_status: "pending", device_online: false }, "Waiting for the device"],
    [{ sync_status: "in_sync", health: "healthy", device_online: false }, "Running"],
    [{ sync_status: "in_sync", health: "unknown", stopped_by_user: true }, "Stopped"],
    [{ sync_status: "pending", stopped_by_user: true }, "Queued"],
    [{ sync_status: "uninstalling", stopped_by_user: true }, "Removing"],
  ])("%j is %s", (item, label) => {
    expect(state(item).label).toBe(label);
  });

  it("says when an install takes longer than usual", () => {
    expect(state({ phase: "installing" }).detail).toContain("several minutes");
    expect(state({ phase: "installing", ordered_at: ago(1200) }).detail).toContain(
      "longer than usual",
    );
  });

  it("knows which apps are still installing", () => {
    const item = (sync_status: string) => ({ sync_status }) as HubInstalledApp;
    expect(["pending", "updating", "in_sync", "failed"].map((s) => isInstalling(item(s)))).toEqual([
      true,
      true,
      false,
      false,
    ]);
  });
});
