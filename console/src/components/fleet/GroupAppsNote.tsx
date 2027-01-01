import { useQuery } from "@tanstack/react-query";

import { listDeviceGroupApps } from "@/api/fleet";
import { listHubApps } from "@/api/hub";
import { versionLabel } from "@/lib/versions";

const SHOWN = 4;

/** Under a group picker: what devices of this group should have. Nothing is installed from here. */
export function GroupAppsNote({
  token,
  organizationId,
  groupId,
}: {
  token: string;
  organizationId: string;
  groupId: string;
}) {
  const apps = useQuery({
    queryKey: ["device-group-apps", organizationId, groupId, token],
    queryFn: () => listDeviceGroupApps(token, organizationId, groupId),
  });
  const saved = (apps.data ?? []).filter((app) => app.saved);
  const hub = useQuery({
    queryKey: ["hub-apps", organizationId, token],
    queryFn: () => listHubApps(token, organizationId),
    enabled: saved.some((app) => app.hub_app),
  });
  if (saved.length === 0) return null;
  const names = saved.map((app) => {
    const title = hub.data?.find((item) => item.slug === app.hub_app)?.title;
    return `${title ?? app.workload_key} ${versionLabel(app.version)}`;
  });
  const more = names.length - SHOWN;
  return (
    <p className="mt-1 text-xs text-muted-foreground" title={names.join(", ")}>
      Apps of this group: {names.slice(0, SHOWN).join(", ")}
      {more > 0 ? ` and ${more} more` : ""}. Install them on the device's Software tab once it is
      online.
    </p>
  );
}
