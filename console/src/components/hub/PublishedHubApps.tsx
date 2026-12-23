import { useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import {
  listPublishedHubApps,
  publishHubApp,
  removePublishedHubApp,
  setPublishedHubAppListed,
} from "@/api/hub";
import { Button } from "@/components/ui/button";

/** For platform admins: the hub apps published on this installation, and uploading one. */
export function PublishedHubApps({ token }: { token: string }) {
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
    mutationFn: (slug: string) => removePublishedHubApp(token, slug),
    onSuccess: refresh,
    onError,
  });

  return (
    <div className="space-y-3 rounded-lg border border-amber-500/50 bg-card p-5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 className="text-xl font-semibold">Published here</h2>
          <p className="text-sm text-muted-foreground">
            Apps you publish as a platform admin, for every organization of this installation.
            Upload the app folder as a .tar.gz (app.toml, README.md, LICENSE.md, icon.svg, files/).
          </p>
        </div>
        <input
          ref={input}
          type="file"
          accept=".tar.gz,.tgz,application/gzip"
          aria-label="App archive"
          className="hidden"
          onChange={(event) => {
            const file = event.target.files?.[0];
            if (file) upload.mutate(file);
            event.target.value = "";
          }}
        />
        <Button type="button" disabled={upload.isPending} onClick={() => input.current?.click()}>
          {upload.isPending ? "Publishing..." : "Publish app"}
        </Button>
      </div>
      {error && (
        <p
          role="alert"
          className="whitespace-pre-wrap rounded-md bg-ember px-2 py-1 text-sm text-midnight"
        >
          {error}
        </p>
      )}
      {published.data && published.data.length > 0 ? (
        <ul className="divide-y divide-border text-sm">
          {published.data.map((app) => (
            <li key={app.slug} className="flex flex-wrap items-center justify-between gap-2 py-2">
              <span>
                <span className="font-medium">{app.title}</span> {app.version}
                {!app.listed && <span className="ml-2 text-muted-foreground">(unlisted)</span>}
                <span className="ml-2 text-muted-foreground">on {app.installed_on} device(s)</span>
              </span>
              <span className="flex gap-2">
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
                  disabled={app.installed_on > 0}
                  title={app.installed_on > 0 ? "Still installed on devices" : undefined}
                  onClick={() => remove.mutate(app.slug)}
                >
                  Remove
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
