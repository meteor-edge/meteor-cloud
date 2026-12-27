import { useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate } from "react-router-dom";

import {
  listPublishedHubApps,
  publishHubApp,
  removePublishedHubApp,
  setPublishedHubAppListed,
  type HubApp,
} from "@/api/hub";
import { Button } from "@/components/ui/button";

/** With the slug: two apps may have the same title. */
const appLabel = (app: HubApp) => `${app.title} ${app.version} (${app.slug})`;

/** For platform admins: three ways to publish an app, and the apps published on this installation. */
export function PublishedHubApps({
  token,
  organizationId,
  apps,
}: {
  token: string;
  organizationId: string;
  /** Every app users see, the ones that come with MeteorCloud too. */
  apps: HubApp[];
}) {
  const navigate = useNavigate();
  const hub = `/organizations/${organizationId}/hub`;
  const queryClient = useQueryClient();
  const input = useRef<HTMLInputElement>(null);
  const [error, setError] = useState<string | null>(null);
  const published = useQuery({
    queryKey: ["hub-published", token],
    queryFn: () => listPublishedHubApps(token),
  });
  const refresh = () => {
    setError(null);
    void queryClient.invalidateQueries({ queryKey: ["hub-published"] });
    void queryClient.invalidateQueries({ queryKey: ["hub-apps"] });
  };
  const onError = (err: Error) => setError(err.message);
  const upload = useMutation({
    mutationFn: (file: File) => publishHubApp(token, file),
    onSuccess: refresh,
    onError,
  });
  const listing = useMutation({
    mutationFn: ({ slug, listed }: { slug: string; listed: boolean }) =>
      setPublishedHubAppListed(token, slug, listed),
    onSuccess: refresh,
    onError,
  });
  const remove = useMutation({
    mutationFn: ({ slug, version }: { slug: string; version: string }) =>
      removePublishedHubApp(token, slug, version),
    onSuccess: refresh,
    onError: (err) => {
      refresh(); // refused when another version was published since: show that one
      onError(err);
    },
  });

  return (
    <div className="space-y-3 rounded-lg border border-amber-500/50 bg-card p-5">
      <div>
        <h2 className="text-xl font-semibold">Publish apps</h2>
        <p className="text-sm text-muted-foreground">
          You are a platform admin: what you publish here every organization of this installation
          can install.
        </p>
      </div>
      <div className="grid gap-3 md:grid-cols-3">
        <div className="space-y-2 rounded-md border border-border p-3 text-sm">
          <p className="font-medium">New app</p>
          <p className="text-muted-foreground">From a container image, with a short form.</p>
          <Button type="button" size="sm" onClick={() => navigate(`${hub}/publish/new`)}>
            Create app
          </Button>
        </div>
        <div className="space-y-2 rounded-md border border-border p-3 text-sm">
          <label htmlFor="edit-app" className="font-medium">
            New version of an app
          </label>
          <p className="text-muted-foreground">See and edit its files, also of built-in apps.</p>
          <input
            id="edit-app"
            list="edit-app-names"
            autoComplete="off"
            placeholder="Search apps"
            className="h-8 w-full rounded-md border border-border bg-background px-2"
            onChange={(event) => {
              const app = apps.find((a) => appLabel(a) === event.target.value);
              if (app) navigate(`${hub}/${app.slug}/edit`);
            }}
          />
          <datalist id="edit-app-names">
            {apps.map((app) => (
              <option key={app.slug} value={appLabel(app)} />
            ))}
          </datalist>
        </div>
        <div className="space-y-2 rounded-md border border-border p-3 text-sm">
          <p className="font-medium">Upload a zip</p>
          <p className="text-muted-foreground">
            A new app or a new version: the app folder with app.toml as a .zip or .tar.gz.
          </p>
          <input
            ref={input}
            type="file"
            accept=".zip,.tar.gz,.tgz,application/zip,application/gzip"
            aria-label="App archive"
            className="hidden"
            onChange={(event) => {
              const file = event.target.files?.[0];
              if (file) upload.mutate(file);
              event.target.value = "";
            }}
          />
          <Button
            type="button"
            size="sm"
            disabled={upload.isPending}
            onClick={() => input.current?.click()}
          >
            {upload.isPending ? "Publishing..." : "Upload"}
          </Button>
        </div>
      </div>
      {error && (
        <p
          role="alert"
          className="whitespace-pre-wrap rounded-md bg-ember px-2 py-1 text-sm text-midnight"
        >
          {error}
        </p>
      )}
      {published.isError && (
        <p role="alert" className="text-sm text-destructive">
          Could not load the published apps: {published.error.message}{" "}
          <button type="button" className="underline" onClick={() => void published.refetch()}>
            Try again
          </button>
        </p>
      )}
      {published.data && published.data.length > 0 ? (
        <ul className="divide-y divide-border text-sm">
          {published.data.map((app) => (
            <li key={app.slug} className="flex flex-wrap items-center justify-between gap-2 py-2">
              <span>
                <span className="font-medium">{app.title}</span> {app.version}
                {!app.listed && <span className="ml-2 text-muted-foreground">(unlisted)</span>}
                {app.builtin && (
                  <span className="ml-2 text-muted-foreground">
                    instead of the built-in version
                  </span>
                )}
                <span className="ml-2 text-muted-foreground">on {app.installed_on} device(s)</span>
              </span>
              <span className="flex gap-2">
                <Link
                  className="inline-flex h-8 items-center rounded-md border border-border px-3 text-sm"
                  to={`${hub}/${app.slug}/edit`}
                  aria-label={`New version of ${app.title}`}
                >
                  New version
                </Link>
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  onClick={() => listing.mutate({ slug: app.slug, listed: !app.listed })}
                >
                  {app.listed ? "Unlist" : "List again"}
                </Button>
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  disabled={app.installed_on > 0 && !app.builtin}
                  title={
                    app.installed_on > 0 && !app.builtin ? "Still installed on devices" : undefined
                  }
                  onClick={() => remove.mutate(app)}
                >
                  {app.builtin ? "Use built-in version" : "Remove"}
                </Button>
              </span>
            </li>
          ))}
        </ul>
      ) : (
        published.data && <p className="text-sm text-muted-foreground">Nothing published yet.</p>
      )}
    </div>
  );
}
