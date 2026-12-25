import { useQuery } from "@tanstack/react-query";
import { Link, useParams } from "react-router-dom";

import { listEndpoints } from "@/api/fleet";
import { useAuth } from "@/auth/AuthContext";
import { httpsPending } from "@/components/fleet/httpsStatus";
import { PublicUrlLink } from "@/components/fleet/PublicUrlLink";
import { AvailabilityBadge } from "@/components/fleet/StatusBadge";
import { LoadingRow } from "@/components/ui/loading";
import { RefreshButton } from "@/components/ui/refresh-button";
import { useRefreshAction } from "@/components/ui/use-refresh-action";

export function EndpointsPage() {
  const { organizationId = "" } = useParams();
  const { token } = useAuth();
  const endpointsQuery = useQuery({
    queryKey: ["endpoints", organizationId, token],
    queryFn: () => listEndpoints(token!, organizationId),
    enabled: Boolean(token && organizationId),
    refetchInterval: (query) => (query.state.data?.some(httpsPending) ? 5_000 : false),
  });
  const { refreshing, refresh } = useRefreshAction(() => endpointsQuery.refetch());

  const items = endpointsQuery.data ?? [];

  return (
    <section className="mx-auto max-w-5xl space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="text-3xl font-semibold tracking-tight">Endpoints</h1>
          <p className="mt-2 text-muted-foreground">
            Public HTTPS hostnames for applications on devices. Each app/port gets its own URL.
          </p>
        </div>
        <RefreshButton
          label="Refresh endpoints"
          spinning={refreshing}
          onClick={() => void refresh()}
        />
      </div>
      {endpointsQuery.isError && (
        <p className="text-sm text-destructive">Could not load endpoints.</p>
      )}
      {items.length === 0 && !endpointsQuery.isLoading ? (
        <p className="rounded-lg border border-dashed border-border p-6 text-sm text-muted-foreground">
          No public URLs yet. Publish an app when deploying to a single device, or from a device
          page.
        </p>
      ) : (
        <div className="overflow-x-auto rounded-md border border-border">
          <table className="w-full min-w-[720px] text-left text-sm">
            <thead className="border-b border-border bg-muted/40 text-muted-foreground">
              <tr>
                <th className="px-4 py-3 font-medium">Hostname</th>
                <th className="px-4 py-3 font-medium">Port</th>
                <th className="px-4 py-3 font-medium">Availability</th>
                <th className="px-4 py-3 font-medium">Enabled</th>
                <th className="px-4 py-3 font-medium">Device</th>
              </tr>
            </thead>
            <tbody>
              {endpointsQuery.isLoading && <LoadingRow colSpan={5} label="Loading endpoints…" />}
              {items.map((item) => (
                <tr key={item.id} className="border-b border-border last:border-0">
                  <td className="px-4 py-3">
                    <PublicUrlLink endpoint={item} className="text-link underline" />
                  </td>
                  <td className="px-4 py-3">{item.port}</td>
                  <td className="px-4 py-3">
                    <AvailabilityBadge status={item.availability} />
                  </td>
                  <td className="px-4 py-3">{item.enabled ? "yes" : "no"}</td>
                  <td className="px-4 py-3">
                    <Link
                      className="text-link underline"
                      to={`/organizations/${organizationId}/devices/${item.device_id}`}
                    >
                      {item.device_id.slice(0, 8)}…
                    </Link>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}
