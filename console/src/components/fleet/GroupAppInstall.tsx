import { useMutation, useQuery } from "@tanstack/react-query";

import { installDeviceGroupApp, listDevicesWithoutApp, type GroupApp } from "@/api/fleet";
import { ApiError } from "@/api/http";
import { getHubApp, listHubApps } from "@/api/hub";
import { MAX_TARGETS } from "@/components/hub/HubDevicePicker";
import { HubInstallSheet } from "@/components/hub/HubInstallSheet";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { Loading } from "@/components/ui/loading";
import { versionLabel } from "@/lib/versions";

type Props = {
  token: string;
  organizationId: string;
  groupId: string;
  app: GroupApp;
  title: string;
  onDone: (notice: string) => void;
  onClose: () => void;
};

const devices = (count: number) => `${count} device${count === 1 ? "" : "s"}`;

/** Shows which devices of the group miss an app, and installs it on them. */
export function GroupAppInstall({
  token,
  organizationId,
  groupId,
  app,
  title,
  onDone,
  onClose,
}: Props) {
  const missing = useQuery({
    queryKey: ["device-group-app-missing", organizationId, groupId, app.workload_key, token],
    queryFn: () => listDevicesWithoutApp(token, organizationId, groupId, app.workload_key),
    // What is confirmed is what is there now.
    gcTime: 0,
    // An open form keeps its devices, also once they have the app.
    refetchOnReconnect: false,
  });
  const hubApp = useQuery({
    queryKey: ["hub-app", organizationId, app.hub_app, token],
    queryFn: () => getHubApp(token, organizationId, app.hub_app!),
    enabled: app.hub_app !== null,
  });
  const catalog = useQuery({
    queryKey: ["hub-apps", organizationId, token],
    queryFn: () => listHubApps(token, organizationId),
    enabled: app.hub_app !== null,
  });
  const ready = (missing.data ?? []).filter((device) => !device.reason);
  const unfit = (missing.data ?? []).filter((device) => device.reason);
  const install = useMutation({
    mutationFn: () =>
      installDeviceGroupApp(
        token,
        organizationId,
        groupId,
        app.workload_key,
        ready.map((device) => device.device_id),
      ),
    onSuccess: ({ skipped }) =>
      onDone(
        `Installing ${title} on ${devices(ready.length - skipped.length)}.` +
          (skipped.length ? ` Skipped ${skipped.length}: ${skipped[0].reason}` : ""),
      ),
    // The group may have changed: show who misses the app now.
    onError: () => void missing.refetch(),
  });

  if (app.hub_app && hubApp.data && ready.length > 0) {
    // A MeteorHub app asks for its settings. It comes in the version MeteorHub has now, so the
    // group's list moves to that one too, unless the user unticks it.
    return (
      <HubInstallSheet
        token={token}
        organizationId={organizationId}
        app={hubApp.data}
        titles={Object.fromEntries((catalog.data ?? []).map((item) => [item.slug, item.title]))}
        initialTargets={ready
          .slice(0, MAX_TARGETS)
          .map((device) => ({ id: device.device_id, name: device.device_name, groupId }))}
        onClose={onClose}
      />
    );
  }

  const error = install.error ?? missing.error ?? hubApp.error;
  return (
    <Dialog
      title={`Install ${title} ${versionLabel(app.version)}`}
      description="With the settings the group has for it."
      onClose={onClose}
    >
      <div className="space-y-4">
        {(missing.isLoading || hubApp.isLoading) && <Loading size="sm" label="Loading devices…" />}
        {missing.isSuccess && ready.length === 0 && (
          <p className="text-sm">No device of the group can get it now.</p>
        )}
        {ready.length > 0 && (
          <ul
            aria-label="Devices"
            className="max-h-60 space-y-1 overflow-y-auto rounded-md border border-border p-3 text-sm"
          >
            {ready.map((device) => (
              <li key={device.device_id} className="truncate" title={device.device_name}>
                {device.device_name}
              </li>
            ))}
          </ul>
        )}
        {unfit.length > 0 && (
          <details className="text-sm text-muted-foreground">
            <summary className="cursor-pointer">Left out ({unfit.length})</summary>
            <ul className="mt-2 max-h-40 space-y-1 overflow-y-auto">
              {unfit.map((device) => (
                <li key={device.device_id}>
                  {device.device_name}: {device.reason}
                </li>
              ))}
            </ul>
          </details>
        )}
        {error && (
          <p role="alert" className="text-sm text-destructive">
            {error instanceof ApiError ? error.message : "Something went wrong. Try again."}
          </p>
        )}
        <div className="flex justify-end gap-2">
          <Button type="button" variant="secondary" onClick={onClose}>
            Cancel
          </Button>
          <Button
            type="button"
            disabled={ready.length === 0 || install.isPending || app.hub_app !== null}
            onClick={() => install.mutate()}
          >
            {install.isPending ? "Installing…" : `Install on ${devices(ready.length)}`}
          </Button>
        </div>
      </div>
    </Dialog>
  );
}
