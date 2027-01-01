import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import type { Artifact } from "@/api/fleet";
import { ApiError } from "@/api/http";
import {
  getHubListing,
  hideFromHub,
  showInHub,
  type HubListing,
  type HubListingFields,
} from "@/api/hub";
import { message } from "@/components/hub/HubAppDialogs";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Loading } from "@/components/ui/loading";

type Props = { token: string; artifact: Artifact };

/**
 * Show in MeteorHub, for platform admins: offers this version to every organization. The box is
 * ticked only while MeteorHub shows this version: it saves at once, both ways.
 */
export function ShowInHubCard({ token, artifact }: Props) {
  const queryClient = useQueryClient();
  // The app page may have changed what is missing: always asked again.
  const queryKey = ["hub-listing", artifact.id, token];
  const query = useQuery({
    queryKey,
    queryFn: () => getHubListing(token, artifact.id),
    retry: (count, error) => !(error instanceof ApiError) && count < 2,
  });
  const [typed, setTyped] = useState<Partial<HubListingFields>>({});
  const [asking, setAsking] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const listing = query.data;
  const fields = { ...listing, ...typed } as HubListing;
  const saved = (text: string) => (data: HubListing) => {
    queryClient.setQueryData(queryKey, data);
    void queryClient.invalidateQueries({ queryKey: ["hub-listing"] });
    void queryClient.invalidateQueries({ queryKey: ["hub-apps"] });
    void queryClient.invalidateQueries({ queryKey: ["hub-app"] });
    setTyped({});
    setAsking(false);
    setError(null);
    setNotice(text);
  };
  const failed = (err: unknown) => {
    setNotice(null);
    setError(message(err, "Could not change MeteorHub. Try again."));
  };
  const show = useMutation({
    mutationFn: () => showInHub(token, artifact.id, fields),
    onSuccess: saved(`MeteorHub shows ${artifact.name} ${artifact.version}.`),
    onError: failed,
  });
  const hide = useMutation({
    mutationFn: () => hideFromHub(token, artifact.id),
    onSuccess: saved(
      `MeteorHub no longer shows ${artifact.name}. Devices that have it keep it, with its settings.`,
    ),
    onError: failed,
  });
  const busy = show.isPending || hide.isPending;

  if (query.isError && !listing) {
    return (
      <section aria-label="MeteorHub" className="rounded-lg border border-border bg-card p-5">
        <h2 className="font-medium">MeteorHub</h2>
        <p className="mt-1 text-sm text-muted-foreground">
          {message(query.error, "Could not load what MeteorHub shows.")}{" "}
          <button type="button" className="underline" onClick={() => void query.refetch()}>
            Try again
          </button>
        </p>
      </section>
    );
  }
  if (!listing) return <Loading label="Loading what MeteorHub shows…" />;

  const set = (change: Partial<HubListingFields>) => setTyped({ ...typed, ...change });
  const blocked = !listing.shown && listing.problems.length > 0;
  const complete = Boolean(fields.category && fields.license.trim().length > 1);
  const other = !listing.shown && listing.offered_version;

  return (
    <section
      aria-label="MeteorHub"
      className="space-y-4 rounded-lg border border-border bg-card p-5 shadow-glow"
    >
      <div>
        <h2 className="font-medium">MeteorHub</h2>
        {listing.helper ? (
          <p className="mt-1 text-sm text-muted-foreground">
            Comes with MeteorCloud. Other apps need it, so it is always there and gets its new
            versions with MeteorCloud.
          </p>
        ) : (
          <>
            <label className="mt-2 flex items-center gap-2 text-sm">
              <input
                type="checkbox"
                checked={listing.shown}
                disabled={busy || blocked}
                onChange={() => {
                  if (listing.shown) hide.mutate();
                  else if (listing.built_in || complete) show.mutate();
                  else {
                    setAsking(true);
                    setNotice(null);
                  }
                }}
              />
              Show in MeteorHub
              {busy && <span className="text-muted-foreground">Saving…</span>}
            </label>
            <p className="mt-1 text-sm text-muted-foreground">
              {listing.shown
                ? "Every organization can install this version. New versions are offered when you show them too."
                : other
                  ? `MeteorHub shows ${other} now. This version takes its place when you tick the box.`
                  : "Every organization on this installation can then install it on its devices."}
              {listing.copies &&
                !listing.shown &&
                " It is copied with its images into meteor-edge; this organization’s app stays private."}
              {listing.built_in &&
                " It is as it comes with MeteorCloud. To change it, make a new version."}
            </p>
            {other && (
              <Button
                type="button"
                size="sm"
                variant="secondary"
                className="mt-2"
                disabled={busy}
                onClick={() => hide.mutate()}
              >
                Remove {other} from MeteorHub
              </Button>
            )}
          </>
        )}
      </div>

      {blocked && !listing.helper && (
        <div className="text-sm">
          <p className="font-medium">Before it can be shown:</p>
          <ul className="mt-1 list-disc space-y-1 pl-5">
            {listing.problems.map((problem) => (
              <li key={problem}>{problem}</li>
            ))}
          </ul>
        </div>
      )}

      {(listing.shown || asking) && !listing.helper && !listing.built_in && (
        <form
          onSubmit={(event) => {
            event.preventDefault();
            show.mutate();
          }}
        >
          {/* While it saves, nothing typed could be lost. */}
          <fieldset disabled={busy} className="space-y-4">
            {!listing.shown && (
              <p className="text-sm font-medium">
                Pick a category and type the license. Then it can be shown.
              </p>
            )}
            <div className="grid gap-3 sm:grid-cols-3">
              <div>
                <Label htmlFor="hub-category">Category</Label>
                <select
                  id="hub-category"
                  className="h-10 w-full rounded-md border border-input bg-field px-3 text-sm"
                  value={fields.category}
                  onChange={(event) => set({ category: event.target.value })}
                >
                  <option value="">Pick one</option>
                  {listing.categories.map((name) => (
                    <option key={name}>{name}</option>
                  ))}
                </select>
              </div>
              <div>
                <Label htmlFor="hub-license">License</Label>
                <Input
                  id="hub-license"
                  placeholder="For example Apache-2.0"
                  value={fields.license}
                  onChange={(event) => set({ license: event.target.value })}
                />
              </div>
              <div>
                <Label htmlFor="hub-homepage">Home page</Label>
                <Input
                  id="hub-homepage"
                  placeholder="https:// (optional)"
                  value={fields.homepage}
                  onChange={(event) => set({ homepage: event.target.value.trim() })}
                />
              </div>
            </div>
            {listing.has_web && (
              <label className="flex items-start gap-2 text-sm">
                <input
                  type="checkbox"
                  className="mt-1"
                  checked={fields.web_login}
                  onChange={(event) => set({ web_login: event.target.checked })}
                />
                <span>
                  Its web page asks for a login
                  <span className="block text-xs text-muted-foreground">
                    If not, the page gets no web address unless someone asks for one: everyone who
                    knows the address could use it.
                  </span>
                </span>
              </label>
            )}
            <details>
              <summary className="cursor-pointer text-sm font-medium">Advanced</summary>
              <div className="mt-3 space-y-4">
                <div>
                  <Label htmlFor="hub-license-text">Text of the license</Label>
                  <textarea
                    id="hub-license-text"
                    className="min-h-24 w-full rounded-md border border-input bg-field px-3 py-2 font-mono text-xs"
                    placeholder="Optional: the name of the license is shown without it."
                    value={fields.license_text}
                    onChange={(event) => set({ license_text: event.target.value })}
                  />
                </div>
                <SpecialParts parts={listing.special_parts} />
              </div>
            </details>
            <div className="flex gap-2">
              <Button type="submit" size="sm" disabled={busy || !complete}>
                {show.isPending ? "Checking…" : listing.shown ? "Save" : "Show in MeteorHub"}
              </Button>
              {(asking || Object.keys(typed).length > 0) && (
                <Button
                  type="button"
                  size="sm"
                  variant="ghost"
                  disabled={busy}
                  onClick={() => {
                    setTyped({});
                    setAsking(false);
                    setError(null);
                  }}
                >
                  Cancel
                </Button>
              )}
            </div>
          </fieldset>
        </form>
      )}

      {listing.built_in && listing.special_parts.length > 0 && (
        <details>
          <summary className="cursor-pointer text-sm font-medium">Advanced</summary>
          <div className="mt-3">
            <SpecialParts parts={listing.special_parts} />
          </div>
        </details>
      )}

      {error && (
        <p role="alert" className="rounded-md bg-ember px-2 py-1 text-sm font-medium text-midnight">
          {error}
        </p>
      )}
      {notice && (
        <p role="status" className="text-sm">
          {notice}
        </p>
      )}
    </section>
  );
}

/** What the app's form has no fields for. */
function SpecialParts({ parts }: { parts: string[] }) {
  if (!parts.length) return null;
  return (
    <div className="text-sm">
      <p className="font-medium">Special parts</p>
      <p className="text-muted-foreground">
        New versions keep them; the app’s form cannot change them.
      </p>
      <ul className="mt-1 list-disc space-y-1 pl-5">
        {parts.map((part) => (
          <li key={part}>{part}</li>
        ))}
      </ul>
    </div>
  );
}
