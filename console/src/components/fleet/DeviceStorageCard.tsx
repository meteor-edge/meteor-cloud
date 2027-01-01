import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import {
  freeDeviceSpace,
  listDeviceActions,
  listDeviceSoftware,
  type DeviceAction,
  type DeviceSoftware,
} from "@/api/fleet";
import { ApiError } from "@/api/http";
import { Button } from "@/components/ui/button";
import { deviceStorage, type StorageDisk } from "@/lib/deviceStorage";
import { cn, formatBytes, formatDateTime } from "@/lib/utils";

const CONFIRM = `Free up space on this device?

This removes old system logs, Docker's build cache and every image that no container uses, also images built or pulled on the device by hand.

Apps and their data stay. Rolling back an app downloads its image again.`;

function isInFlight(action: DeviceAction | undefined): boolean {
  return action?.state === "pending" || action?.state === "sent";
}

function cleanupNote(action: DeviceAction): string {
  if (isInFlight(action)) {
    return "Waiting for the device.";
  }
  if (action.state === "failed") {
    return `Cleanup failed: ${action.last_error ?? "the device could not do it."}`;
  }
  const when = action.reported_at ? ` Cleaned up ${formatDateTime(action.reported_at)}.` : "";
  return `${action.output ?? "Done."}${when}`;
}

/** One disk: how full it is, then what uses it, biggest first. */
function Disk({ disk }: { disk: StorageDisk }) {
  const used = 1 - disk.free / disk.total;
  return (
    <section aria-label={disk.name}>
      <p className="flex items-baseline justify-between gap-3 text-sm">
        <span className="font-medium">{disk.name}</span>
        <span className={cn("tabular-nums", used >= 0.9 && "text-ember")}>
          {used >= 0.9 && "Nearly full: "}
          {formatBytes(disk.free)} free of {formatBytes(disk.total)}
        </span>
      </p>
      <ul className="mt-2 space-y-1.5">
        {disk.rows.map((row) => (
          <li key={row.label} className="flex items-center gap-3 text-sm">
            <span
              className="w-32 shrink-0 truncate text-muted-foreground sm:w-48"
              title={row.label}
            >
              {row.label}
            </span>
            <span aria-hidden className="h-1.5 min-w-0 flex-1 overflow-hidden rounded bg-muted">
              <span
                className="block h-full bg-aurora"
                style={{ width: `${Math.min(100, (row.bytes / disk.total) * 100)}%` }}
              />
            </span>
            <span className="w-20 shrink-0 text-right tabular-nums">{formatBytes(row.bytes)}</span>
          </li>
        ))}
      </ul>
    </section>
  );
}

/** What each app takes, biggest first. */
function Apps({ software }: { software: DeviceSoftware[] }) {
  const apps = software
    .flatMap(({ id, workload_key, disk }) =>
      disk ? [{ id, name: workload_key, ...disk, total: disk.images + disk.data + disk.logs }] : [],
    )
    .sort((a, b) => b.total - a.total);
  if (apps.length === 0) {
    return null;
  }
  return (
    <details className="rounded-md border border-border">
      <summary className="cursor-pointer select-none px-3 py-2 text-sm text-muted-foreground hover:text-foreground">
        By app ({apps.length})
      </summary>
      <div className="overflow-x-auto border-t border-border p-3">
        <table className="w-full min-w-[480px] table-fixed text-left text-sm">
          <thead className="text-xs text-muted-foreground">
            <tr>
              <th className="w-2/5 py-1.5 pr-3 font-medium">App</th>
              <th className="py-1.5 pr-3 font-medium">Images</th>
              <th className="py-1.5 pr-3 font-medium">Data</th>
              <th className="py-1.5 pr-3 font-medium">Logs</th>
              <th className="py-1.5 font-medium">Total</th>
            </tr>
          </thead>
          <tbody>
            {apps.map((app) => (
              <tr key={app.id} className="border-t border-border tabular-nums">
                <td className="truncate py-1.5 pr-3" title={app.name}>
                  {app.name}
                </td>
                <td className="py-1.5 pr-3">{formatBytes(app.images)}</td>
                <td className="py-1.5 pr-3">{formatBytes(app.data)}</td>
                <td className="py-1.5 pr-3">{formatBytes(app.logs)}</td>
                <td className="py-1.5">{formatBytes(app.total)}</td>
              </tr>
            ))}
          </tbody>
        </table>
        <p className="mt-2 text-xs text-muted-foreground">
          An image that several apps share counts for each of them.
        </p>
      </div>
    </details>
  );
}

type Props = {
  token: string;
  organizationId: string;
  deviceId: string;
  metrics: Record<string, unknown> | null;
  /** The user may clean up, and the device's agent can. */
  canFreeSpace: boolean;
};

/** What uses the device's disk, and a button to clean it up. */
export function DeviceStorageCard({
  token,
  organizationId,
  deviceId,
  metrics,
  canFreeSpace,
}: Props) {
  const queryClient = useQueryClient();
  const disks = deviceStorage(metrics);
  const shown = disks.length > 0;
  const softwareQuery = useQuery({
    queryKey: ["device-software", organizationId, deviceId, token],
    queryFn: () => listDeviceSoftware(token, organizationId, deviceId),
    enabled: shown,
    refetchInterval: 60_000,
  });
  const actionsKey = ["device-actions", organizationId, deviceId];
  const actionsQuery = useQuery({
    queryKey: actionsKey,
    queryFn: () => listDeviceActions(token, organizationId, deviceId),
    enabled: shown && canFreeSpace,
    refetchInterval: (query) => (query.state.data?.actions.some(isInFlight) ? 5000 : 30000),
  });
  const cleanup = useMutation({
    mutationFn: () => freeDeviceSpace(token, organizationId, deviceId),
    onSuccess: async (data) => {
      await queryClient.cancelQueries({ queryKey: actionsKey });
      queryClient.setQueryData(actionsKey, data);
    },
  });
  // An agent that does not measure its disk shows no card.
  if (!shown) {
    return null;
  }
  const last = actionsQuery.data?.actions.find((action) => action.kind === "free_space");

  return (
    <div className="space-y-4 rounded-lg border border-border bg-card p-4 shadow-glow sm:p-5">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 className="text-base font-semibold">Storage</h2>
          <p className="mt-1 text-xs text-muted-foreground">Measured every 30 minutes.</p>
        </div>
        {canFreeSpace && (
          <Button
            variant="outline"
            disabled={cleanup.isPending || isInFlight(last)}
            onClick={() => {
              if (window.confirm(CONFIRM)) {
                cleanup.mutate();
              }
            }}
          >
            Free up space
          </Button>
        )}
      </div>
      {last && <p className="text-sm text-muted-foreground">{cleanupNote(last)}</p>}
      {cleanup.isError && (
        <p className="text-sm text-destructive">
          {cleanup.error instanceof ApiError
            ? cleanup.error.message
            : "The request could not be saved."}
        </p>
      )}
      <div className={cn("grid gap-6", disks.length > 1 && "lg:grid-cols-2")}>
        {disks.map((disk) => (
          <Disk key={disk.name} disk={disk} />
        ))}
      </div>
      <Apps software={softwareQuery.data ?? []} />
    </div>
  );
}
