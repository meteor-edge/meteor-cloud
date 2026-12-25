import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import {
  listArtifactApplications,
  updateApplication,
  type ArtifactApplication,
} from "@/api/fleet/applications";
import { Button } from "@/components/ui/button";
import { cardClass, errorText } from "@/pages/rules/shared";

/** Turns an app's access to MeteorCloud off and on. Hidden until the app was deployed once. */
export function ArtifactAccess({
  token,
  organizationId,
  artifactId,
  canManage,
}: {
  token: string;
  organizationId: string;
  artifactId: string;
  canManage: boolean;
}) {
  const query = useQuery({
    queryKey: ["applications", organizationId, "artifact", artifactId, token],
    queryFn: () => listArtifactApplications(token, organizationId, artifactId),
  });

  if (query.isError) {
    return (
      <p className="text-sm text-destructive" role="alert">
        {errorText(query.error, "Could not load whether this app may connect to MeteorCloud.")}
      </p>
    );
  }
  const apps = query.data ?? [];
  if (apps.length === 0) return null;

  return (
    <section
      aria-label="Connection to MeteorCloud"
      className={`divide-y divide-border text-sm ${cardClass}`}
    >
      {apps.map((app) => (
        <AccessRow
          key={app.id}
          token={token}
          organizationId={organizationId}
          app={app}
          // One identity is the normal case and needs no name.
          showName={apps.length > 1}
          canManage={canManage}
        />
      ))}
    </section>
  );
}

function AccessRow({
  token,
  organizationId,
  app,
  showName,
  canManage,
}: {
  token: string;
  organizationId: string;
  app: ArtifactApplication;
  showName: boolean;
  canManage: boolean;
}) {
  const queryClient = useQueryClient();
  const toggle = useMutation({
    mutationFn: (enabled: boolean) => updateApplication(token, organizationId, app.id, { enabled }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["applications", organizationId] }),
  });
  const others = app.other_artifacts.join(", ");

  return (
    <div className="flex flex-wrap items-center justify-between gap-3 py-3 first:pt-0 last:pb-0">
      <div className="min-w-0 max-w-3xl">
        <h2 className="font-semibold">
          Connection to MeteorCloud{showName && ` as ${app.slug}`}:{" "}
          {app.enabled ? "on" : "turned off"}
        </h2>
        <p className="mt-1 text-muted-foreground">
          {app.enabled
            ? "Lets the app send data and receive commands. Turning it off stops that on every device, while the app itself keeps running."
            : "The app cannot send data or receive commands on any device, and cannot be deployed until you turn it on."}
        </p>
        {others && (
          <p className="mt-1">
            {app.enabled ? "Turning it off also affects" : "This also affects"}: {others}
          </p>
        )}
        {toggle.isError && (
          <p className="mt-1 text-destructive" role="alert">
            {errorText(toggle.error, "Could not save the change.")}
          </p>
        )}
      </div>
      {canManage && (
        <Button
          size="sm"
          variant="outline"
          disabled={toggle.isPending}
          aria-label={showName ? `Turn ${app.enabled ? "off" : "on"} ${app.slug}` : undefined}
          onClick={() => toggle.mutate(!app.enabled)}
        >
          {app.enabled ? "Turn off" : "Turn on"}
        </Button>
      )}
    </div>
  );
}
