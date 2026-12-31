import { useEffect, useRef, useState } from "react";
import { keepPreviousData, useQuery, useQueryClient } from "@tanstack/react-query";
import { Box } from "lucide-react";
import { Link } from "react-router-dom";

import { listArtifactPackages, type ArtifactKind, type ArtifactPackage } from "@/api/fleet";
import { getHubApp, listHubApps, type HubApp } from "@/api/hub";
import { ARTIFACT_KIND_LABELS } from "@/components/artifacts/artifactTypes";
import { deployArtifactPath, hubSlugOf } from "@/components/deployments/deployLinks";
import { HubIcon } from "@/components/hub/HubIcon";
import { HubInstallSheet } from "@/components/hub/HubInstallSheet";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";

/**
 * Containers only; the API lists one kind at a time. OS updates replace the whole system and reboot
 * the device, so they are deployed from their own Artifacts tab.
 */
const KINDS: ArtifactKind[] = ["docker", "docker_compose"];
const PER_KIND = 20;

const ROW =
  "flex w-full items-center gap-3 rounded-md border border-border px-3 py-2.5 text-left hover:border-primary disabled:opacity-60 disabled:hover:border-border";

function useDebounced(value: string, ms: number): string {
  const [settled, setSettled] = useState(value);
  useEffect(() => {
    const timer = setTimeout(() => setSettled(value), ms);
    return () => clearTimeout(timer);
  }, [value, ms]);
  return settled;
}

type Props = {
  token: string;
  organizationId: string;
  deviceId: string;
  /** hub.install: also lists the MeteorHub apps. */
  canInstallHub: boolean;
  /** artifact.create: offers New app. */
  canCreate: boolean;
  /** Slugs of the MeteorHub apps the device has: those are changed on their row. */
  installedHubApps: string[];
  onClose: () => void;
};

/** Pick an app for one device: an own one goes on in the Deploy wizard, a MeteorHub one in its form. */
export function DeployAppSheet({
  token,
  organizationId,
  deviceId,
  canInstallHub,
  canCreate,
  installedHubApps,
  onClose,
}: Props) {
  const queryClient = useQueryClient();
  const [text, setText] = useState("");
  const [slug, setSlug] = useState<string | null>(null);
  const search = useDebounced(text.trim(), 250);
  const dialog = useRef<HTMLDivElement>(null);

  const own = useQuery({
    queryKey: ["artifact-packages", organizationId, "deploy-app", deviceId, search, token],
    queryFn: async () => {
      const pages = await Promise.all(
        KINDS.map((kind) =>
          listArtifactPackages(token, organizationId, {
            kind,
            device_id: deviceId,
            search: search || undefined,
            page_size: PER_KIND,
          }),
        ),
      );
      return {
        items: pages
          .flatMap((page) => page.items)
          .sort((a, b) => b.latest.created_at.localeCompare(a.latest.created_at)),
        more: pages.some((page) => page.total > page.items.length),
      };
    },
    placeholderData: keepPreviousData,
  });
  const hub = useQuery({
    queryKey: ["hub-apps", organizationId, token],
    queryFn: () => listHubApps(token, organizationId),
    enabled: canInstallHub,
  });
  const chosen = useQuery({
    queryKey: ["hub-app", organizationId, slug, token],
    queryFn: () => getHubApp(token, organizationId, slug!),
    enabled: slug !== null,
  });

  useEffect(() => {
    const opener = document.activeElement as HTMLElement | null;
    dialog.current?.querySelector("input")?.focus();
    return () => opener?.focus?.();
  }, []);

  const hubApps = (hub.data ?? []).filter(
    (app) =>
      !app.hidden &&
      `${app.title} ${app.summary}`.toLowerCase().includes(text.trim().toLowerCase()),
  );
  // In meteor-edge, the MeteorHub apps are artifacts too: listed once, below.
  const ownApps = (own.data?.items ?? []).filter((app) => !hubSlugOf(app.latest));
  const nothing =
    own.isSuccess && (!canInstallHub || hub.isSuccess) && !ownApps.length && !hubApps.length;

  if (chosen.data) {
    return (
      <HubInstallSheet
        token={token}
        organizationId={organizationId}
        app={chosen.data}
        titles={Object.fromEntries((hub.data ?? []).map((app) => [app.slug, app.title]))}
        deviceId={deviceId}
        onClose={() => {
          void queryClient.invalidateQueries({ queryKey: ["device-software", organizationId] });
          onClose();
        }}
      />
    );
  }

  return (
    <div
      className="fixed inset-0 z-50 flex justify-end bg-black/40"
      onKeyDown={(event) => {
        if (event.key === "Escape") onClose();
      }}
    >
      <div
        ref={dialog}
        role="dialog"
        aria-modal="true"
        aria-labelledby="deploy-app-title"
        className="h-full w-full max-w-xl space-y-5 overflow-y-auto border-l border-border bg-card p-6 shadow-lg"
      >
        <div className="flex items-start justify-between gap-3">
          <h2 id="deploy-app-title" className="text-xl font-semibold">
            Deploy app
          </h2>
          <Button variant="ghost" size="sm" onClick={onClose} aria-label="Close">
            ✕
          </Button>
        </div>
        <Input
          type="search"
          placeholder="Search apps"
          aria-label="Search apps"
          value={text}
          onChange={(event) => setText(event.target.value)}
        />
        {(own.isError || hub.isError || chosen.isError) && (
          <p role="alert" className="text-sm text-destructive">
            Could not load {chosen.isError ? "the app" : "all apps"}. Try again.
          </p>
        )}
        {(own.isLoading || (canInstallHub && hub.isLoading)) && (
          <p className="text-sm text-muted-foreground">Loading apps…</p>
        )}

        {ownApps.length > 0 && (
          <AppList title="Your apps">
            {ownApps.map((app) => (
              <OwnApp
                key={`${app.kind}/${app.name}`}
                app={app}
                to={deployArtifactPath(organizationId, app.latest.id, deviceId)}
              />
            ))}
            {own.data?.more && (
              <li className="text-xs text-muted-foreground">Search to find more.</li>
            )}
          </AppList>
        )}
        {hubApps.length > 0 && (
          <AppList title="MeteorHub">
            {hubApps.map((app) => (
              <HubRow
                key={app.slug}
                app={app}
                installed={installedHubApps.includes(app.slug)}
                busy={slug === app.slug && chosen.isFetching}
                onPick={() => {
                  if (slug === app.slug) void chosen.refetch();
                  setSlug(app.slug);
                }}
              />
            ))}
          </AppList>
        )}
        {nothing && (
          <p className="text-sm text-muted-foreground">
            {text ? "No app matches." : "No apps yet."}
          </p>
        )}

        {canCreate && (
          <p className="border-t border-border pt-4 text-sm text-muted-foreground">
            Not in the list?{" "}
            <Link
              className="text-link hover:underline"
              to={`/organizations/${organizationId}/artifacts/new?${new URLSearchParams({ device_id: deviceId })}`}
            >
              New app
            </Link>{" "}
            from an image, a Compose file or a folder.
          </p>
        )}
      </div>
    </div>
  );
}

function AppList({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <section className="space-y-2">
      <h3 className="text-sm font-medium text-muted-foreground">{title}</h3>
      <ul className="space-y-2" aria-label={title}>
        {children}
      </ul>
    </section>
  );
}

function OwnApp({ app, to }: { app: ArtifactPackage; to: string }) {
  return (
    <li>
      <Link to={to} className={ROW}>
        <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-muted">
          <Box className="h-5 w-5 text-muted-foreground" aria-hidden />
        </span>
        <span className="min-w-0 flex-1">
          <span className="block truncate text-sm font-medium">{app.name}</span>
          <span className="block truncate text-xs text-muted-foreground">
            {ARTIFACT_KIND_LABELS[app.kind]}
          </span>
        </span>
        <span className="max-w-[9rem] shrink-0 truncate font-mono text-xs text-muted-foreground">
          {app.latest.version}
        </span>
      </Link>
    </li>
  );
}

function HubRow({
  app,
  installed,
  busy,
  onPick,
}: {
  app: HubApp;
  installed: boolean;
  busy: boolean;
  onPick: () => void;
}) {
  return (
    <li>
      <button type="button" className={ROW} disabled={installed || busy} onClick={onPick}>
        <HubIcon src={app.icon} className="h-9 w-9 p-1.5" />
        <span className="min-w-0 flex-1">
          <span className="block truncate text-sm font-medium">{app.title}</span>
          <span className="block truncate text-xs text-muted-foreground" title={app.summary}>
            {app.summary}
          </span>
        </span>
        <span className="max-w-[9rem] shrink-0 truncate font-mono text-xs text-muted-foreground">
          {installed ? "Installed" : busy ? "Opening…" : app.version}
        </span>
      </button>
    </li>
  );
}
