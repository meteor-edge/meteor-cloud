import type { HubInstalledApp } from "@/api/hub";
import { formatDuration } from "@/lib/utils";

/** A device that has not reported for this long is taken as offline. */
const OFFLINE_SECONDS = 180;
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

/** What an installed app is doing, in words, and why it may take a while. */
export function installState(
  item: HubInstalledApp,
  now = Date.now(),
): { label: string; detail?: string } {
  if (item.sync_status === "in_sync") return { label: HEALTH[item.health] ?? "Starting" };
  if (!isInstalling(item)) return { label: DONE[item.sync_status] ?? item.sync_status };

  const seen = item.device_last_seen_at;
  if (!seen || now - Date.parse(seen) > OFFLINE_SECONDS * 1000) {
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
