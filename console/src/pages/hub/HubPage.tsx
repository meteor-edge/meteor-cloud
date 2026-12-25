import { useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link, useParams } from "react-router-dom";

import { getMyAccess } from "@/api/access";
import { listHubApps, listHubInstalled } from "@/api/hub";
import { getOrganization } from "@/api/organizations";
import { useAuth } from "@/auth/AuthContext";
import { HubIcon } from "@/components/hub/HubIcon";
import { InstalledHubApps } from "@/components/hub/InstalledHubApps";
import { isInstalling } from "@/components/hub/installState";
import { PublishedHubApps } from "@/components/hub/PublishedHubApps";
import { Input } from "@/components/ui/input";
import { canInstallHubApps, canRollbackDeployments, canUninstallHubApps } from "@/lib/permissions";

/** MeteorHub: the ready-made apps, apart from the organization's own artifacts. */
export function HubPage() {
  const { organizationId = "" } = useParams();
  const { token } = useAuth();
  const [search, setSearch] = useState("");
  const [category, setCategory] = useState("");
  const enabled = Boolean(token && organizationId);

  const org = useQuery({
    queryKey: ["organization", organizationId, token],
    queryFn: () => getOrganization(token!, organizationId),
    enabled,
  });
  const role = org.data?.current_user_role;
  const apps = useQuery({
    queryKey: ["hub-apps", organizationId, token],
    queryFn: () => listHubApps(token!, organizationId),
    enabled,
  });
  const installed = useQuery({
    queryKey: ["hub-installed", organizationId, token],
    queryFn: () => listHubInstalled(token!, organizationId),
    enabled,
    refetchInterval: (query) => (query.state.data?.some(isInstalling) ? 5_000 : 15_000),
  });

  const access = useQuery({
    queryKey: ["my-access", token],
    queryFn: () => getMyAccess(token!),
    enabled: Boolean(token),
  });

  const listed = useMemo(() => (apps.data ?? []).filter((app) => !app.hidden), [apps.data]);
  const categories = useMemo(
    () => [...new Set(listed.flatMap((app) => app.categories))].sort(),
    [listed],
  );
  const shown = listed.filter((app) => {
    const text = `${app.title} ${app.summary}`.toLowerCase();
    return (
      (!category || app.categories.includes(category)) && text.includes(search.trim().toLowerCase())
    );
  });
  const base = `/organizations/${organizationId}/hub`;

  return (
    <section className="mx-auto max-w-6xl space-y-6">
      <div>
        <h1 className="text-3xl font-semibold tracking-tight">MeteorHub</h1>
        <p className="mt-2 text-muted-foreground">
          Ready-made apps for your devices. Your own uploads are under Artifacts.
        </p>
      </div>

      {(apps.isError || installed.isError) && (
        <p role="alert" className="rounded-md bg-ember px-2 py-1 text-sm font-medium text-midnight">
          Could not load MeteorHub.
        </p>
      )}

      <div className="flex flex-wrap gap-2">
        <Input
          className="max-w-xs"
          placeholder="Search apps"
          aria-label="Search apps"
          value={search}
          onChange={(event) => setSearch(event.target.value)}
        />
        <div className="flex flex-wrap gap-1" role="group" aria-label="Categories">
          {["", ...categories].map((name) => (
            <button
              key={name || "all"}
              type="button"
              aria-pressed={category === name}
              className={`rounded-full border px-3 py-1 text-sm ${
                category === name ? "border-primary bg-primary/10" : "border-border"
              }`}
              onClick={() => setCategory(name)}
            >
              {name || "All"}
            </button>
          ))}
        </div>
      </div>

      {apps.isLoading ? (
        <p className="text-sm text-muted-foreground">Loading apps...</p>
      ) : shown.length === 0 ? (
        <p className="rounded-lg border border-border bg-card p-5 text-sm text-muted-foreground">
          No app matches.
        </p>
      ) : (
        <ul className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
          {shown.map((app) => (
            <li key={app.slug}>
              <Link
                to={`${base}/${app.slug}`}
                className="flex h-full gap-4 rounded-lg border border-border bg-card p-5 shadow-glow hover:border-primary"
              >
                <HubIcon src={app.icon} className="h-12 w-12" />
                <div className="min-w-0 space-y-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-semibold">{app.title}</span>
                    {app.published && (
                      <span className="rounded bg-amber-500/15 px-1.5 text-xs text-amber-700 dark:text-amber-300">
                        Published here
                      </span>
                    )}
                    {app.maturity === "beta" && (
                      <span className="rounded bg-muted px-1.5 text-xs text-muted-foreground">
                        beta
                      </span>
                    )}
                  </div>
                  <p className="text-sm text-muted-foreground">{app.summary}</p>
                  <p className="text-xs text-muted-foreground">
                    {app.version} · {app.license.spdx}
                  </p>
                </div>
              </Link>
            </li>
          ))}
        </ul>
      )}

      {access.data?.platform_admin && token && (
        <PublishedHubApps token={token} organizationId={organizationId} apps={listed} />
      )}

      <div className="space-y-3">
        <h2 className="text-xl font-semibold">On your devices</h2>
        {installed.data && token && (
          <InstalledHubApps
            token={token}
            organizationId={organizationId}
            items={installed.data}
            now={installed.dataUpdatedAt}
            apps={apps.data ?? []}
            canInstall={canInstallHubApps(role)}
            canUninstall={canUninstallHubApps(role)}
            canRollback={canInstallHubApps(role) && canRollbackDeployments(role)}
          />
        )}
      </div>
    </section>
  );
}
