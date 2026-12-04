import { useQuery } from "@tanstack/react-query";

import { listDeployedApps, type DeployedApp } from "@/api/fleet";

/** The device's single-container apps (Run an app), keyed by workload. */
export function useDeployedApps(
  token: string,
  organizationId: string,
  deviceId: string,
  enabled: boolean,
) {
  const query = useQuery({
    queryKey: ["deployed-apps", organizationId, deviceId, token],
    queryFn: () => listDeployedApps(token, organizationId, deviceId),
    enabled: enabled && Boolean(token && organizationId && deviceId),
  });
  const byWorkload = new Map<string, DeployedApp>();
  for (const app of query.data ?? []) {
    if (app.spec.image) {
      byWorkload.set(app.workload_key, app);
    }
  }
  return byWorkload;
}
