import type { HubInstalledApp } from "@/api/hub";
import { formatDuration } from "@/lib/utils";

/** An install older than this is said to take longer than usual. */
const SLOW_SECONDS = 15 * 60;

const DONE: Record<string, string> = {
  failed: "Failed",
  rolled_back: "Rolled back",
  uninstalling: "Removing",
};
const HEALTH: Record<string, string> = { healthy: "Running", unhealthy: "Not healthy" };

export function isInstalling(item: HubInstalledApp): boolean {
  return item.sync_status === "pending" || item.sync_status === "updating";
}

/** What an installed app is doing at `now`, in words, and why it may take a while. */
export function installState(
  item: HubInstalledApp,
  now: number,
): { label: string; detail?: string } {
  // Someone stopped the app; a newer order (an update, removing it) goes before that.
  if (item.stopped_by_user && !isInstalling(item) && item.sync_status !== "uninstalling") {
    return { label: "Stopped" };
  }
  if (item.sync_status === "in_sync") return { label: HEALTH[item.health] ?? "Starting" };
  if (!isInstalling(item)) return { label: DONE[item.sync_status] ?? item.sync_status };

  if (!item.device_online) {
    return {
      label: "Waiting for the device",
      detail: "The device is offline. The install goes on when it is back.",
    };
  }
  if (item.sync_status === "pending") {
    return { label: "Queued", detail: "A device installs one app at a time." };
  }
  if (item.phase === "verifying") {
    return item.health === "healthy"
      ? { label: "Running", detail: "The device watches it for a moment before it is done." }
      : { label: "Starting", detail: "The device waits for the app to answer." };
  }
  const seconds = Math.max(0, Math.round((now - Date.parse(item.ordered_at)) / 1000));
  const since = `Ordered ${formatDuration(seconds)} ago.`;
  return {
    label: "Downloading and starting",
    detail:
      seconds > SLOW_SECONDS
        ? `${since} This takes longer than usual: check the device's connection and free disk space.`
        : `${since} A large app can take several minutes the first time.`,
  };
}
