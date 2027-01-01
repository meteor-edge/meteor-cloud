import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link, useParams } from "react-router-dom";

import { getMyAccess } from "@/api/access";
import { getHubApp, listHubApps } from "@/api/hub";
import { getOrganization } from "@/api/organizations";
import { useAuth } from "@/auth/AuthContext";
import { HubIcon } from "@/components/hub/HubIcon";
import { Markdown } from "@/components/assistant/Markdown";
import { HubInstallSheet } from "@/components/hub/HubInstallSheet";
import { Button } from "@/components/ui/button";
import { canInstallHubApps } from "@/lib/permissions";

/** One MeteorHub app: what it does, what it needs, and Install. */
export function HubAppPage() {
  const { organizationId = "", slug = "" } = useParams();
  const { token } = useAuth();
  // The app whose install sheet is open: going to another app closes it.
  const [installing, setInstalling] = useState<string | null>(null);
  const page = `${organizationId}/${slug}`;
  const [showLicense, setShowLicense] = useState(false);
  const enabled = Boolean(token && organizationId && slug);

  const org = useQuery({
    queryKey: ["organization", organizationId, token],
    queryFn: () => getOrganization(token!, organizationId),
    enabled,
  });
  const app = useQuery({
    queryKey: ["hub-app", organizationId, slug, token],
    queryFn: () => getHubApp(token!, organizationId, slug),
    enabled,
  });
  const apps = useQuery({
    queryKey: ["hub-apps", organizationId, token],
    queryFn: () => listHubApps(token!, organizationId),
    enabled,
  });
  const access = useQuery({
    queryKey: ["my-access", token],
    queryFn: () => getMyAccess(token!),
    enabled: Boolean(token),
  });
  const titles = Object.fromEntries((apps.data ?? []).map((item) => [item.slug, item.title]));
  const detail = app.data;
  const canInstall = canInstallHubApps(org.data?.current_user_role) && detail && !detail.hidden;

  return (
    <section className="mx-auto max-w-4xl space-y-6">
      <Link
        to={`/organizations/${organizationId}/hub`}
        className="text-sm text-muted-foreground underline"
      >
        MeteorHub
      </Link>
      {app.isLoading && <p className="text-sm text-muted-foreground">Loading…</p>}
      {app.isError && (
        <p role="alert" className="rounded-md bg-ember px-2 py-1 text-sm font-medium text-midnight">
          Could not load this app.
        </p>
      )}
      {detail && (
        <>
          <div className="flex flex-wrap items-start gap-4">
            <HubIcon src={detail.icon} className="h-16 w-16" />
            <div className="min-w-0 flex-1">
              <h1 className="text-3xl font-semibold tracking-tight">{detail.title}</h1>
              <p className="mt-1 text-muted-foreground">{detail.summary}</p>
            </div>
            {access.data?.platform_admin && !detail.hidden && (
              <Link
                to={`/organizations/${organizationId}/hub/${slug}/edit`}
                className="inline-flex h-10 items-center rounded-md border border-border px-4 text-sm font-medium"
              >
                Edit files
              </Link>
            )}
            {canInstall && <Button onClick={() => setInstalling(page)}>Install</Button>}
          </div>

          <dl className="grid gap-3 rounded-lg border border-border bg-card p-5 text-sm sm:grid-cols-2">
            <div>
              <dt className="text-muted-foreground">Version</dt>
              <dd>
                {detail.version}
                {detail.maturity === "beta" && " (beta)"}
              </dd>
            </div>
            <div>
              <dt className="text-muted-foreground">Runs on</dt>
              <dd>{detail.architectures.join(", ")}</dd>
            </div>
            <div>
              <dt className="text-muted-foreground">Needs on the device</dt>
              <dd>
                {detail.memory_mb} MB memory, {detail.disk_mb} MB disk
              </dd>
            </div>
            <div>
              <dt className="text-muted-foreground">Comes with</dt>
              <dd>
                {detail.requires_apps.length
                  ? detail.requires_apps.map((name) => titles[name] ?? name).join(", ")
                  : "Nothing else"}
              </dd>
            </div>
            <div>
              <dt className="text-muted-foreground">Data</dt>
              <dd>
                {detail.sends_data
                  ? "Sent to MeteorCloud through the bridge"
                  : "Stays on the device"}
              </dd>
            </div>
            <div>
              <dt className="text-muted-foreground">Web page</dt>
              <dd>
                {detail.web
                  ? `${detail.web.label}, with a web address${detail.web.default_off ? " if you ask for one" : ""}`
                  : "None"}
              </dd>
            </div>
            {detail.variants.length > 1 && (
              <div>
                <dt className="text-muted-foreground">Builds</dt>
                <dd>
                  One per device type ({detail.variants.join(", ")}). Each device gets the build
                  that fits it.
                </dd>
              </div>
            )}
            <div>
              <dt className="text-muted-foreground">License</dt>
              <dd>
                <button
                  type="button"
                  className="underline"
                  onClick={() => setShowLicense((open) => !open)}
                >
                  {detail.license.spdx}
                </button>
                {detail.license.notes && (
                  <p className="text-xs text-muted-foreground">{detail.license.notes}</p>
                )}
              </dd>
            </div>
          </dl>

          {showLicense && (
            <pre className="max-h-96 overflow-auto whitespace-pre-wrap rounded-lg border border-border bg-card p-4 text-xs">
              {detail.license_text}
            </pre>
          )}

          <div className="rounded-lg border border-border bg-card p-5">
            <Markdown text={detail.readme} />
            <a
              href={detail.homepage}
              target="_blank"
              rel="noreferrer"
              className="mt-4 inline-block text-sm underline"
            >
              Project website
            </a>
          </div>

          {installing === page && token && (
            <HubInstallSheet
              token={token}
              organizationId={organizationId}
              app={detail}
              titles={titles}
              onClose={() => setInstalling(null)}
            />
          )}
        </>
      )}
    </section>
  );
}
