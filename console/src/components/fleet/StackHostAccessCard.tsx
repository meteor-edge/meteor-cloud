import { FormEvent, useState } from "react";

import { updateDeviceType, type DeviceType } from "@/api/fleet";
import { ApiError } from "@/api/http";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";

/** What stacks and Run an app containers may use of a device of this type (capabilities.stack). */
export type StackHostAccess = {
  devices: string[];
  host_paths: string[];
  host_network: boolean;
  privileged: boolean;
};

export function stackHostAccess(deviceType: Pick<DeviceType, "capabilities">): StackHostAccess {
  const raw = (deviceType.capabilities?.stack ?? {}) as Partial<StackHostAccess>;
  return {
    devices: Array.isArray(raw.devices) ? raw.devices : [],
    host_paths: Array.isArray(raw.host_paths) ? raw.host_paths : [],
    host_network: raw.host_network === true,
    privileged: raw.privileged === true,
  };
}

function lines(text: string): string[] {
  return text
    .split(/[\n,]/)
    .map((line) => line.trim())
    .filter(Boolean);
}

export function StackHostAccessCard({
  deviceType,
  canManage,
  token,
  organizationId,
  onSaved,
}: {
  deviceType: DeviceType;
  canManage: boolean;
  token: string;
  organizationId: string;
  onSaved: () => Promise<unknown>;
}) {
  const current = stackHostAccess(deviceType);
  const [devices, setDevices] = useState(current.devices.join("\n"));
  const [hostPaths, setHostPaths] = useState(current.host_paths.join("\n"));
  const [hostNetwork, setHostNetwork] = useState(current.host_network);
  const [privileged, setPrivileged] = useState(current.privileged);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function onSubmit(event: FormEvent) {
    event.preventDefault();
    setError(null);
    setSaving(true);
    try {
      await updateDeviceType(token, organizationId, deviceType.id, {
        capabilities: {
          ...deviceType.capabilities,
          stack: {
            devices: lines(devices),
            host_paths: lines(hostPaths),
            host_network: hostNetwork,
            privileged,
          },
        },
      });
      await onSaved();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not save the host access settings.");
    } finally {
      setSaving(false);
    }
  }

  const nothing =
    !current.devices.length &&
    !current.host_paths.length &&
    !current.host_network &&
    !current.privileged;

  return (
    <form
      className="space-y-4 rounded-lg border border-border bg-card p-6 shadow-glow"
      onSubmit={onSubmit}
      aria-label="Host access"
    >
      <div>
        <h2 className="text-lg font-semibold">Host access</h2>
        <p className="mt-1 text-sm text-muted-foreground">
          What stacks and apps (Run an app) may use of the device itself. Nothing is allowed until
          you allow it here, and a stack or app that needs more is refused for this device type.
        </p>
      </div>
      {error && (
        <p className="rounded-md bg-ember px-2 py-1 text-sm font-medium text-midnight">{error}</p>
      )}
      {!canManage ? (
        nothing ? (
          <p className="text-sm text-muted-foreground">
            Stacks and apps may not use devices or host paths.
          </p>
        ) : (
          <ul className="space-y-1 text-sm">
            {current.devices.length > 0 && <li>Devices: {current.devices.join(", ")}</li>}
            {current.host_paths.length > 0 && <li>Host paths: {current.host_paths.join(", ")}</li>}
            {current.host_network && <li>Device network allowed</li>}
            {current.privileged && <li>Privileged containers allowed</li>}
          </ul>
        )
      ) : (
        <>
          <div className="grid gap-3 md:grid-cols-2">
            <div>
              <Label htmlFor="stack-devices">Devices</Label>
              <textarea
                id="stack-devices"
                className="mt-1 h-24 w-full rounded-md border border-border bg-background p-2 font-mono text-sm"
                placeholder={"/dev/video0\n/dev/ttyUSB*"}
                value={devices}
                onChange={(event) => setDevices(event.target.value)}
              />
              <p className="mt-1 text-xs text-muted-foreground">
                One per line. End with * for a family, such as /dev/ttyUSB*.
              </p>
            </div>
            <div>
              <Label htmlFor="stack-host-paths">Host paths</Label>
              <textarea
                id="stack-host-paths"
                className="mt-1 h-24 w-full rounded-md border border-border bg-background p-2 font-mono text-sm"
                placeholder="/opt/models"
                value={hostPaths}
                onChange={(event) => setHostPaths(event.target.value)}
              />
              <p className="mt-1 text-xs text-muted-foreground">
                Directories stacks and apps may mount, with everything under them.
              </p>
            </div>
          </div>
          <label className="flex items-center gap-2 text-sm">
            <input
              type="checkbox"
              checked={hostNetwork}
              onChange={(event) => setHostNetwork(event.target.checked)}
            />
            Allow the device&apos;s network (network_mode: host)
          </label>
          <label className="flex items-center gap-2 text-sm">
            <input
              type="checkbox"
              checked={privileged}
              onChange={(event) => setPrivileged(event.target.checked)}
            />
            Allow privileged containers (full access to the device)
          </label>
          <Button type="submit" disabled={saving}>
            Save host access
          </Button>
        </>
      )}
    </form>
  );
}
