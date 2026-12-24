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

/** A slug the API accepts (2-63 of a-z, 0-9, "-", starting with a letter), like the server's. */
function applicationSlug(name: string): string {
  let slug = slugify(name);
  if (!slug) return "";
  if (!/^[a-z]/.test(slug)) slug = `app-${slug}`;
  slug = slug.slice(0, 63).replace(/-+$/, "");
  return slug.length < 2 ? `${slug}0` : slug;
}

function summary(app: Application): string {
  const p = app.permissions;
  const publish = p.publish ?? [];
  const sends = p.publish_any
    ? "Sends data to any stream"
    : publish.length
      ? `Sends data to ${publish.join(", ")} only`
      : "Cannot send data";
  return p.receive_commands ? `${sends} · receives commands` : sends;
}

/** Stream limits for apps that should not send to any stream. Hidden by default. */
function StreamLimits({
  id,
  publish,
  read,
  subscribe,
  onPublish,
  onRead,
  onSubscribe,
}: {
  id: string;
  publish: string;
  read: string;
  subscribe: string;
  onPublish: (value: string) => void;
  onRead: (value: string) => void;
  onSubscribe: (value: string) => void;
}) {
  return (
    <div className="mt-3 grid gap-3 md:grid-cols-3">
      <div>
        <Label htmlFor={`${id}-publish`}>Only send to</Label>
        <Input
          id={`${id}-publish`}
          className="mt-1"
          value={publish}
          onChange={(event) => onPublish(event.target.value)}
          placeholder="any stream"
        />
      </div>
      <div>
        <Label htmlFor={`${id}-read`}>May read history of</Label>
        <Input
          id={`${id}-read`}
          className="mt-1"
          value={read}
          onChange={(event) => onRead(event.target.value)}
          placeholder="energy.**"
        />
      </div>
      <div>
        <Label htmlFor={`${id}-subscribe`}>May receive live</Label>
        <Input
          id={`${id}-subscribe`}
          className="mt-1"
          value={subscribe}
          onChange={(event) => onSubscribe(event.target.value)}
          placeholder="energy.**"
        />
      </div>
      <p className="text-xs text-muted-foreground md:col-span-3">
        Stream patterns, comma-separated: <code>*</code> is one part, a final <code>**</code> is the
        rest. Leave &ldquo;Only send to&rdquo; empty to allow any stream.
      </p>
    </div>
  );
}

function SettingsEditor({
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
  const p = app.permissions;
  const [publish, setPublish] = useState(p.publish_any ? "" : (p.publish ?? []).join(", "));
  const [read, setRead] = useState((p.read ?? []).join(", "));
  const [subscribe, setSubscribe] = useState((p.subscribe ?? []).join(", "));
  const [receiveCommands, setReceiveCommands] = useState(Boolean(p.receive_commands));
  // Off only for an application that may not send at all; saving keeps that unless changed here.
  const [sends, setSends] = useState(Boolean(p.publish_any) || (p.publish ?? []).length > 0);

  function onSubmit(event: FormEvent) {
    event.preventDefault();
    const only = sends ? patterns(publish) : [];
    onSave({
      ...p,
      publish_any: sends && only.length === 0,
      publish: only,
      read: patterns(read),
      subscribe: patterns(subscribe),
      receive_commands: receiveCommands,
    });
  }

  return (
    <form
      className="mt-3 w-full space-y-3"
      onSubmit={onSubmit}
      aria-label={`Settings of ${app.slug}`}
    >
      <label className="flex items-center gap-2 text-sm">
        <input
          type="checkbox"
          checked={sends}
          onChange={(event) => setSends(event.target.checked)}
        />
        Sends data
      </label>
      <label className="flex items-center gap-2 text-sm">
        <input
          type="checkbox"
          checked={receiveCommands}
          onChange={(event) => setReceiveCommands(event.target.checked)}
        />
        Receives commands
      </label>
      <details open={!p.publish_any}>
        <summary className="cursor-pointer text-sm font-medium">Limit streams (advanced)</summary>
        <StreamLimits
          id={`edit-${app.id}`}
          publish={publish}
          read={read}
          subscribe={subscribe}
          onPublish={setPublish}
          onRead={setRead}
          onSubscribe={setSubscribe}
        />
      </details>
      <div className="flex gap-2">
        <Button type="submit" size="sm" disabled={saving}>
          {saving ? "Saving…" : "Save"}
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
  const [publish, setPublish] = useState("");
  const [read, setRead] = useState("");
  const [subscribe, setSubscribe] = useState("");
  const [receiveCommands, setReceiveCommands] = useState(true);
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
    mutationFn: () => {
      const only = patterns(publish);
      return createApplication(token!, organizationId, {
        slug: applicationSlug(name),
        name: name.trim(),
        permissions: {
          publish_any: only.length === 0,
          publish: only,
          read: patterns(read),
          subscribe: patterns(subscribe),
          receive_commands: receiveCommands,
        },
      });
    },
    onSuccess: () => {
      setName("");
      setPublish("");
      setRead("");
      setSubscribe("");
      setReceiveCommands(true);
      refresh();
    },
  });
  const toggle = useMutation({
    mutationFn: (app: Application) =>
      updateApplication(token!, organizationId, app.id, { enabled: !app.enabled }),
    onSuccess: refresh,
  });
  const save = useMutation({
    mutationFn: ({ app, permissions }: { app: Application; permissions: ApplicationPermissions }) =>
      updateApplication(token!, organizationId, app.id, { permissions }),
    onSuccess: (_saved, { app }) => {
      // Another application's editor may be open by now: leave it as it is.
      setEditing((current) => (current === app.id ? null : current));
      refresh();
    },
  });

  function onCreate(event: FormEvent) {
    event.preventDefault();
    create.mutate();
  }

  const error = applications.error ?? create.error ?? toggle.error ?? save.error;

  return (
    <section className="mx-auto max-w-6xl space-y-6">
      <div>
        <h1 className="text-3xl font-semibold tracking-tight">Applications</h1>
        <p className="mt-2 max-w-2xl text-muted-foreground">
          An application is the identity an SDK app runs as. Deploying a Docker or Compose app
          creates one for you, so most apps need nothing here. Every message is stored with the app
          and device that sent it, so one app cannot pass as another.
        </p>
      </div>
      {error && (
        <p className="text-sm text-destructive" role="alert">
          {errorText(error, "Could not load applications.")}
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
                <span className="font-medium">{app.name}</span>
                {app.name !== app.slug && (
                  <span className="ml-1 text-muted-foreground">{app.slug}</span>
                )}
                {!app.enabled && <span className="ml-2 text-xs text-muted-foreground">off</span>}
                <div className="text-muted-foreground">{summary(app)}</div>
              </div>
              {canManage && (
                <div className="flex gap-2">
                  <Button
                    size="sm"
                    variant="outline"
                    aria-expanded={editing === app.id}
                    onClick={() => setEditing(editing === app.id ? null : app.id)}
                  >
                    Settings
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
                <SettingsEditor
                  app={app}
                  saving={save.isPending}
                  onSave={(permissions) => save.mutate({ app, permissions })}
                  onCancel={() => setEditing(null)}
                />
              )}
            </li>
          ))}
        </ul>
      )}
      {canManage && (
        <form className={`space-y-4 ${cardClass}`} onSubmit={onCreate}>
          <div>
            <h2 className="text-lg font-semibold">Create an application</h2>
            <p className="mt-1 text-sm text-muted-foreground">
              Only for code that runs outside a Deploy, for example on your laptop or a server.
            </p>
          </div>
          <div className="max-w-md">
            <Label htmlFor="app-name">Name</Label>
            <Input
              id="app-name"
              className="mt-1"
              value={name}
              onChange={(event) => setName(event.target.value)}
              required
              maxLength={63}
              placeholder="meter"
            />
          </div>
          <label className="flex items-center gap-2 text-sm">
            <input
              type="checkbox"
              checked={receiveCommands}
              onChange={(event) => setReceiveCommands(event.target.checked)}
            />
            Receives commands
          </label>
          <details>
            <summary className="cursor-pointer text-sm font-medium">
              Limit streams (advanced)
            </summary>
            <StreamLimits
              id="app"
              publish={publish}
              read={read}
              subscribe={subscribe}
              onPublish={setPublish}
              onRead={setRead}
              onSubscribe={setSubscribe}
            />
          </details>
          <Button type="submit" disabled={create.isPending || !applicationSlug(name)}>
            {create.isPending ? "Creating…" : "Create application"}
          </Button>
        </form>
      )}
    </section>
  );
}
