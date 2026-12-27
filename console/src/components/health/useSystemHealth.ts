import { useQuery } from "@tanstack/react-query";

import type { ServiceHealth, ServiceStatus } from "@/api/systemHealth";
import { getSystemHealth } from "@/api/systemHealth";

/** Platform admins only: the API refuses everyone else. */
export function useSystemHealth(token: string | null) {
  return useQuery({
    queryKey: ["system-health", token],
    queryFn: () => getSystemHealth(token!),
    enabled: Boolean(token),
    refetchInterval: 30_000,
    retry: false,
  });
}

const URGENCY: Record<ServiceStatus, number> = { down: 0, problem: 1, off: 2, working: 3 };

/** What needs attention first; otherwise in the server's order. */
export function byUrgency(services: ServiceHealth[]): ServiceHealth[] {
  return [...services].sort((a, b) => URGENCY[a.status] - URGENCY[b.status]);
}

export function isBroken(service: ServiceHealth): boolean {
  return service.status === "down" || service.status === "problem";
}
