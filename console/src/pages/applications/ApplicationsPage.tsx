import { FormEvent, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useParams } from "react-router-dom";

import {
  createApplication,
  listApplications,
  updateApplication,
  type Application,
  type ApplicationPermissions,
} from "@/api/fleet/applications";
import { useAuth } from "@/auth/AuthContext";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { canManageApplications, slugify } from "@/lib/permissions";
import { cardClass, errorText, useOrgRole } from "@/pages/rules/shared";

function patterns(value: string): string[] {
  return value
    .split(/[,\s]+/)
    .map((item) => item.trim())
    .filter(Boolean);
}

function permissionText(app: Application): string {
  const publish = app.permissions.publish ?? [];
  const streams = publish.length ? `publish ${publish.join(", ")}` : "no publish streams";
  return app.permissions.receive_commands ? `${streams} · receives commands` : streams;
}

/** Inline form that changes an application's stream patterns and command permission. */
function PermissionsEditor({
  app,
  saving,
  onSave,
  onCancel,
}: {
  app: Application;
  saving: boolean;
  onSave: (permissions: ApplicationPermissions) => void;
  onCancel: () => void;
}) {
  const [publish, setPublish] = useState((app.permissions.publish ?? []).join(", "));
  const [read, setRead] = useState((app.permissions.read ?? []).join(", "));
  const [subscribe, setSubscribe] = useState((app.permissions.subscribe ?? []).join(", "));
  const [receiveCommands, setReceiveCommands] = useState(Boolean(app.permissions.receive_commands));
  const id = `edit-${app.id}`;

  function onSubmit(event: FormEvent) {
    event.preventDefault();
    onSave({
      ...app.permissions,
      publish: patterns(publish),
      read: patterns(read),
      subscribe: patterns(subscribe),
      receive_commands: receiveCommands,
    });
  }

  return (
    <form
      className="mt-3 w-full space-y-3"
      onSubmit={onSubmit}
      aria-label={`Permissions of ${app.slug}`}
    >
      <div className="grid gap-3 md:grid-cols-3">
        <div>
          <Label htmlFor={`${id}-publish`}>May publish</Label>
          <Input
            id={`${id}-publish`}
            className="mt-1"
            value={publish}
            onChange={(event) => setPublish(event.target.value)}
            placeholder={`${app.slug}.**`}
          />
        </div>
        <div>
          <Label htmlFor={`${id}-read`}>May read</Label>
          <Input
            id={`${id}-read`}
            className="mt-1"
            value={read}
            onChange={(event) => setRead(event.target.value)}
          />
        </div>
        <div>
          <Label htmlFor={`${id}-subscribe`}>May subscribe</Label>
          <Input
            id={`${id}-subscribe`}
            className="mt-1"
            value={subscribe}
            onChange={(event) => setSubscribe(event.target.value)}
          />
        </div>
      </div>
      <p className="text-xs text-muted-foreground">
        Comma-separated patterns. Takes effect within seconds, with no redeploy.
      </p>
      <label className="flex items-center gap-2 text-sm">
        <input
          type="checkbox"
          checked={receiveCommands}
          onChange={(event) => setReceiveCommands(event.target.checked)}
        />
        May receive commands
      </label>
      <div className="flex gap-2">
        <Button type="submit" size="sm" disabled={saving}>
          {saving ? "Saving…" : "Save permissions"}
        </Button>
        <Button type="button" size="sm" variant="ghost" onClick={onCancel}>
          Cancel
        </Button>
      </div>
    </form>
  );
}

export function ApplicationsPage() {
  const { organizationId = "" } = useParams();
  const { token } = useAuth();
  const queryClient = useQueryClient();
  const canManage = canManageApplications(useOrgRole(organizationId));
  const [name, setName] = useState("");
  const [slug, setSlug] = useState("");
  const [publish, setPublish] = useState("");
  const [read, setRead] = useState("");
  const [subscribe, setSubscribe] = useState("");
  const [receiveCommands, setReceiveCommands] = useState(false);
  const [editing, setEditing] = useState<string | null>(null);
  const enabled = Boolean(token && organizationId);
  const applications = useQuery({
    queryKey: ["applications", organizationId, token],
    queryFn: () => listApplications(token!, organizationId),
    enabled,
  });
  const refresh = () =>
    queryClient.invalidateQueries({ queryKey: ["applications", organizationId] });
  const create = useMutation({
    mutationFn: () =>
      createApplication(token!, organizationId, {
        slug: slugify(slug || name),
        name: name.trim(),
        permissions: {
          publish: patterns(publish),
          read: patterns(read || publish),
          subscribe: patterns(subscribe || publish),
          receive_commands: receiveCommands,
        },
      }),
    onSuccess: () => {
      setName("");
      setSlug("");
      setPublish("");
      setRead("");
      setSubscribe("");
      setReceiveCommands(false);
      refresh();
    },
  });
  const toggle = useMutation({
    mutationFn: (app: Application) =>
      updateApplication(token!, organizationId, app.id, { enabled: !app.enabled }),
    onSuccess: refresh,
  });
  const savePermissions = useMutation({
    mutationFn: ({ app, permissions }: { app: Application; permissions: ApplicationPermissions }) =>
      updateApplication(token!, organizationId, app.id, { permissions }),
    onSuccess: () => {
      setEditing(null);
      refresh();
    },
  });

  function onCreate(event: FormEvent) {
    event.preventDefault();
    create.mutate();
  }

  return (
    <section className="mx-auto max-w-6xl space-y-6">
      <div>
        <h1 className="text-3xl font-semibold tracking-tight">Applications</h1>
        <p className="mt-2 max-w-2xl text-muted-foreground">
          An application is the identity an SDK app runs as. Deploying a Docker or Compose app
          creates one named after the artifact, which may publish to streams under its own name. Use
          Edit permissions when the app publishes elsewhere. The device mounts the token; you do not
          copy one onto the device.
        </p>
      </div>
      {(applications.error || create.error || toggle.error || savePermissions.error) && (
        <p className="text-sm text-destructive" role="alert">
          {errorText(
            applications.error ?? create.error ?? toggle.error ?? savePermissions.error,
            "Could not load applications.",
          )}
        </p>
      )}
      {applications.data && (
        <ul className={`divide-y divide-border text-sm ${cardClass}`}>
          {applications.data.length === 0 && (
            <li className="py-3 text-muted-foreground">No applications yet.</li>
          )}
          {applications.data.map((app) => (
            <li key={app.id} className="flex flex-wrap items-center justify-between gap-2 py-3">
              <div>
                <span className="font-medium">{app.name}</span>{" "}
                <span className="text-muted-foreground">{app.slug}</span>
                {!app.enabled && <span className="ml-2 text-xs text-muted-foreground">off</span>}
                <div className="text-muted-foreground">{permissionText(app)}</div>
              </div>
              {canManage && (
                <div className="flex gap-2">
                  <Button
                    size="sm"
                    variant="outline"
                    aria-expanded={editing === app.id}
                    onClick={() => setEditing(editing === app.id ? null : app.id)}
                  >
                    Edit permissions
                  </Button>
                  <Button
                    size="sm"
                    variant="outline"
                    disabled={toggle.isPending}
                    onClick={() => toggle.mutate(app)}
                  >
                    {app.enabled ? "Disable" : "Enable"}
                  </Button>
                </div>
              )}
              {canManage && editing === app.id && (
                <PermissionsEditor
                  app={app}
                  saving={savePermissions.isPending}
                  onSave={(permissions) => savePermissions.mutate({ app, permissions })}
                  onCancel={() => setEditing(null)}
                />
              )}
            </li>
          ))}
        </ul>
      )}
      {canManage && (
        <form className={`space-y-4 ${cardClass}`} onSubmit={onCreate}>
          <h2 className="text-lg font-semibold">Create an application</h2>
          <div className="grid gap-3 md:grid-cols-2">
            <div>
              <Label htmlFor="app-name">Name</Label>
              <Input
                id="app-name"
                className="mt-1"
                value={name}
                onChange={(event) => setName(event.target.value)}
                required
                maxLength={120}
              />
            </div>
            <div>
              <Label htmlFor="app-slug">Slug</Label>
              <Input
                id="app-slug"
                className="mt-1"
                value={slug}
                onChange={(event) => setSlug(event.target.value)}
                placeholder={slugify(name) || "meter"}
                maxLength={63}
              />
            </div>
            <div className="md:col-span-2">
              <Label htmlFor="app-publish">Publish streams</Label>
              <Input
                id="app-publish"
                className="mt-1"
                value={publish}
                onChange={(event) => setPublish(event.target.value)}
                placeholder="energy.**"
              />
              <p className="mt-1 text-xs text-muted-foreground">
                Comma-separated patterns. Read and subscribe default to the same patterns.
              </p>
            </div>
            <div>
              <Label htmlFor="app-read">Read streams</Label>
              <Input
                id="app-read"
                className="mt-1"
                value={read}
                onChange={(event) => setRead(event.target.value)}
                placeholder="same as publish"
              />
            </div>
            <div>
              <Label htmlFor="app-subscribe">Subscribe streams</Label>
              <Input
                id="app-subscribe"
                className="mt-1"
                value={subscribe}
                onChange={(event) => setSubscribe(event.target.value)}
                placeholder="same as publish"
              />
            </div>
          </div>
          <label className="flex items-center gap-2 text-sm">
            <input
              type="checkbox"
              checked={receiveCommands}
              onChange={(event) => setReceiveCommands(event.target.checked)}
            />
            Receive commands
          </label>
          <Button type="submit" disabled={create.isPending || !name.trim()}>
            {create.isPending ? "Creating…" : "Create application"}
          </Button>
        </form>
      )}
    </section>
  );
}
