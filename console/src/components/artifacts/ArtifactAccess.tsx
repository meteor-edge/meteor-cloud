import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { getArtifactApplication, updateApplication } from "@/api/fleet/applications";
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
  const queryClient = useQueryClient();
  const query = useQuery({
    queryKey: ["applications", organizationId, "artifact", artifactId, token],
    queryFn: () => getArtifactApplication(token, organizationId, artifactId),
  });
  const app = query.data;
  const toggle = useMutation({
    mutationFn: (enabled: boolean) =>
      updateApplication(token, organizationId, app!.id, { enabled }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["applications", organizationId] }),
  });

  if (query.isError) {
    return (
      <p className="text-sm text-destructive" role="alert">
        {errorText(query.error, "Could not load whether this app may connect to MeteorCloud.")}
      </p>
    );
  }
  if (!app) return null;

  return (
    <section
      aria-label="Connection to MeteorCloud"
      className={`flex flex-wrap items-center justify-between gap-3 text-sm ${cardClass}`}
    >
      <div>
        <h2 className="font-semibold">
          Connection to MeteorCloud: {app.enabled ? "on" : "turned off"}
        </h2>
        <p className="mt-1 text-muted-foreground">
          {app.enabled
            ? "This app may connect to MeteorCloud, for example to send data. Turning it off stops that on every device, while the app itself keeps running."
            : "This app cannot send data or receive commands on any device, and cannot be deployed until you turn it on."}
        </p>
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
          onClick={() => toggle.mutate(!app.enabled)}
        >
          {app.enabled ? "Turn off" : "Turn on"}
        </Button>
      )}
    </section>
  );
}
