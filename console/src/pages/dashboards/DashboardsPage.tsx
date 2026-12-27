import { useQuery } from "@tanstack/react-query";
import { LayoutDashboard } from "lucide-react";
import { Link, useParams, useSearchParams } from "react-router-dom";

import { listDashboards } from "@/api/dashboards";
import { useAuth } from "@/auth/AuthContext";
import { NewDashboardDialog } from "@/components/dashboards/NewDashboardDialog";
import { Button } from "@/components/ui/button";
import { Loading } from "@/components/ui/loading";
import { canManageDashboards } from "@/lib/permissions";
import { formatRelativeTime } from "@/lib/utils";
import { errorText, useOrgRole } from "@/pages/rules/shared";

export function DashboardsPage() {
  const { organizationId = "" } = useParams();
  const { token } = useAuth();
  const dashboards = useQuery({
    queryKey: ["dashboards", organizationId, token],
    queryFn: () => listDashboards(token!, organizationId),
    enabled: Boolean(token && organizationId),
  });
  const rows = dashboards.data ?? [];
  const canManage = canManageDashboards(useOrgRole(organizationId));
  // `?new` opens the dialog, so a device page can link straight to it.
  const [params, setParams] = useSearchParams();
  const newButton = canManage && (
    <Button type="button" onClick={() => setParams({ new: "1" })}>
      New dashboard
    </Button>
  );

  return (
    <section className="mx-auto max-w-6xl space-y-6">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-3xl font-semibold tracking-tight">Dashboards</h1>
          <p className="mt-2 max-w-2xl text-muted-foreground">
            The numbers you care about on one page, from your devices and the apps that run on them.
            Everyone in the organization sees the same dashboards.
          </p>
        </div>
        {rows.length > 0 && newButton}
      </div>

      {dashboards.isLoading && <Loading label="Loading dashboards…" />}
      {dashboards.isError && (
        <p className="text-sm text-destructive" role="alert">
          {errorText(dashboards.error, "Could not load dashboards.")}
        </p>
      )}
      {dashboards.data && rows.length === 0 && (
        <div className="rounded-lg border border-border bg-card p-8 text-center shadow-glow">
          <LayoutDashboard className="mx-auto h-8 w-8 text-muted-foreground" aria-hidden />
          <h2 className="mt-3 font-semibold">No dashboards yet</h2>
          <p className="mx-auto mt-1 max-w-md text-sm text-muted-foreground">
            A dashboard shows the metrics you choose, for one device or many.
            {canManage ? "" : " Ask an administrator to create one."}
          </p>
          {newButton && <div className="mt-4">{newButton}</div>}
        </div>
      )}
      {rows.length > 0 && (
        <ul className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
          {rows.map((row) => (
            <li key={row.id} className="min-w-0">
              <Link
                to={`/organizations/${organizationId}/dashboards/${row.id}`}
                className="block rounded-lg border border-border bg-card p-4 shadow-glow transition hover:bg-secondary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
              >
                <span className="block truncate font-semibold" title={row.name}>
                  {row.name}
                </span>
                <span
                  className="mt-1 block truncate text-sm text-muted-foreground"
                  title={row.updated_by_name ? `Changed by ${row.updated_by_name}` : undefined}
                >
                  {row.panel_count} {row.panel_count === 1 ? "panel" : "panels"} · changed{" "}
                  {formatRelativeTime(row.updated_at)}
                  {row.updated_by_name ? ` by ${row.updated_by_name}` : ""}
                </span>
              </Link>
            </li>
          ))}
        </ul>
      )}
      {canManage && token && params.has("new") && (
        <NewDashboardDialog
          token={token}
          organizationId={organizationId}
          initialDeviceId={params.get("device")}
          onClose={() => setParams({}, { replace: true })}
        />
      )}
    </section>
  );
}
