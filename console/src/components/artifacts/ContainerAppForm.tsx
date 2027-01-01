import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate } from "react-router-dom";

import { createImageArtifact, listArtifacts, listDeviceTypes, type AppSetting } from "@/api/fleet";
import { ApiError } from "@/api/http";
import { getOrganization } from "@/api/organizations";
import { DeviceTypeChecklist } from "@/components/artifacts/DeviceTypeChecklist";
import { ImageChecks, useImageChecks, volumeNameFor } from "@/components/artifacts/ImageChecks";
import {
  artifactVersionsPath,
  hasVersionNumber,
  nextFreeVersion,
  versionTaken,
} from "@/components/artifacts/artifactTypes";
import { defaultWorkloadName, installPath } from "@/components/deployments/deployLinks";
import { useKeepInHub } from "@/components/hub/useKeepInHub";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { WorkloadSettingsFields } from "@/components/workloads/WorkloadSettingsFields";
import {
  ENV_NAME_RE,
  firstProblem,
  workloadFields,
  workloadOptions,
  workloadProblems,
  workloadSettingsFrom,
  type PortRow,
} from "@/components/workloads/workloadSettings";
import { canManageDeployments } from "@/lib/permissions";
import { looksSecret, SECRET_ENV_NAME } from "@/lib/stackCompose";

/** A variable of the container: a fixed value, or one each Deploy asks for. */
type Variable = { name: string; value: string; asked: boolean };

/** "ghcr.io/acme/web:1.4@sha256:…" is the image "web" with the tag "1.4". */
export function splitImage(image: string): { name: string; tag: string } {
  const [reference] = image.trim().split("@");
  const last = reference.split("/").pop() ?? "";
  const [name, tag = ""] = last.split(":");
  return { name, tag };
}

/** The spec and settings of the variables; a password is always asked for, never saved. */
export function variablesToSave(variables: Variable[]): {
  env: Record<string, string>;
  settings: AppSetting[];
} {
  const env: [string, string][] = [];
  const settings: AppSetting[] = [];
  for (const { name, value, asked } of variables) {
    if (!name) continue;
    if (!asked) {
      env.push([name, value]);
      continue;
    }
    const secret = looksSecret(name);
    settings.push({
      name,
      label: name,
      type: secret ? "password" : "text",
      help: "",
      required: secret || !value,
      default: secret ? null : value || null,
      options: [],
    });
  }
  // Not by assignment: "__proto__" is a name like any other.
  return { env: Object.fromEntries(env), settings };
}

export function variablesProblem(variables: Variable[]): string | null {
  const names = variables.map((item) => item.name).filter(Boolean);
  const twice = names.find((name, index) => names.indexOf(name) !== index);
  if (twice) return `${twice} is there twice.`;
  // What a Deploy asks for has a stricter name (AppSetting on the server).
  const bad = variables.find(
    ({ name, asked }) => name && !(asked ? SECRET_ENV_NAME : ENV_NAME_RE).test(name),
  );
  return bad
    ? bad.asked
      ? `${bad.name}: a variable that is asked for has only letters, digits and "_".`
      : `${bad.name}: a variable has letters, digits, "_", "." and "-", and starts with no digit.`
    : null;
}

/** A value everyone could read, although its name says password: maybe fine (MAX_TOKENS=4096). */
export function readableSecret(variables: Variable[]): string | null {
  const readable = variables.find((item) => !item.asked && item.value && looksSecret(item.name));
  return readable
    ? `${readable.name} looks like a password, and everyone in the organization can read it here. If it is one, tick "Ask with every Deploy".`
    : null;
}

/** A device port two container ports would share: the container could not start. */
function portTwice(ports: PortRow[]): string | null {
  const taken = ports.map((port) => port.host).filter(Boolean);
  const twice = taken.find((port, index) => taken.indexOf(port) !== index);
  return twice ? `Port ${twice} of the device is there twice.` : null;
}

/** The device port for a container's: the same, 80 as 8080, or the next one that is free. */
function freeDevicePort(container: string, ports: PortRow[]): string {
  const taken = ports.map((port) => port.host);
  // Ports below 1024 are often taken by the device itself.
  let port = Number(container) < 1024 ? 8000 + Number(container) : Number(container);
  while (taken.includes(String(port))) port += 1;
  return String(port);
}

/** An app of one container: its image, then only what the image needs. */
export function ContainerAppForm({
  token,
  organizationId,
  deviceId = null,
}: {
  token: string;
  organizationId: string;
  /** The device a following Deploy starts with. */
  deviceId?: string | null;
}) {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const [image, setImage] = useState("");
  // null: suggested from the image, until the user types one.
  const [typedName, setName] = useState<string | null>(null);
  const [typedVersion, setVersion] = useState<string | null>(null);
  const [settings, setSettings] = useState(() => workloadSettingsFrom({}));
  const [variables, setVariables] = useState<Variable[]>([]);
  const [deviceTypeIds, setDeviceTypeIds] = useState<string[]>([]);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const suggested = splitImage(image);
  const name = (typedName ?? suggested.name).trim();
  const orgQuery = useQuery({
    queryKey: ["organization", organizationId, token],
    queryFn: () => getOrganization(token, organizationId),
  });
  const canDeploy = canManageDeployments(orgQuery.data?.current_user_role);
  const typesQuery = useQuery({
    queryKey: ["device-types", organizationId, token],
    queryFn: () => listDeviceTypes(token, organizationId),
  });
  const versionsQuery = useQuery({
    queryKey: ["artifacts", organizationId, { kind: "docker", name }, token],
    queryFn: () => listArtifacts(token, organizationId, { kind: "docker", name, page_size: 100 }),
    enabled: Boolean(name),
  });
  const versions = (versionsQuery.data?.items ?? []).map((item) => item.version);
  const fromTag = hasVersionNumber(suggested.tag) && !versionTaken(suggested.tag, versions);
  const version = (typedVersion ?? (fromTag ? suggested.tag : nextFreeVersion(versions))).trim();

  const checksQuery = useImageChecks(token, organizationId, [image], deviceTypeIds);
  const check = checksQuery.data?.find((item) => item.image === image.trim());
  const mounted = [...settings.volumes.split("\n"), ...settings.binds.split("\n")]
    .map((line) => line.trim().split(":")[1] ?? "")
    .filter(Boolean);
  const openPorts = settings.ports.map((port) => port.container);
  const closedPorts = (check?.ports ?? [])
    .filter((port) => port.endsWith("/tcp"))
    .map((port) => port.replace("/tcp", ""))
    .filter((port) => !openPorts.includes(port));

  const problem =
    firstProblem(workloadProblems(settings, workloadOptions("docker"))) ??
    variablesProblem(variables) ??
    portTwice(settings.ports) ??
    (versionTaken(version, versions) ? `${name} ${version} already exists.` : null);
  const hub = useKeepInHub(token, versionsQuery.data?.items[0]?.id);
  const canSave = Boolean(image.trim() && name && version) && !problem && !saving;

  const setVariable = (index: number, change: Partial<Variable>) =>
    setVariables(variables.map((item, at) => (at === index ? { ...item, ...change } : item)));

  async function onSave(deploy: boolean) {
    setError(null);
    setSaving(true);
    const { fields } = workloadFields(settings);
    const { env, settings: asked } = variablesToSave(variables);
    try {
      const artifact = await createImageArtifact(token, organizationId, {
        image: image.trim(),
        name,
        version,
        device_type_ids: deviceTypeIds,
        spec: { container_name: defaultWorkloadName(name), ...fields, env },
        // Also when empty: settings of an earlier version would win over the values here.
        page: { settings: asked },
      });
      const notice = await hub.keep(artifact.id);
      await queryClient.invalidateQueries({ queryKey: ["artifacts", organizationId] });
      navigate(
        deploy && !notice
          ? installPath(organizationId, artifact, deviceId)
          : artifactVersionsPath(organizationId, { kind: artifact.kind, name: artifact.name }),
        { state: { notice } },
      );
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not save the app. Try again.");
      setSaving(false);
    }
  }

  return (
    <form
      aria-label="App from one container"
      className="space-y-6"
      onSubmit={(event) => {
        event.preventDefault();
        if (canSave) void onSave(false);
      }}
    >
      <div className="space-y-4 rounded-lg border border-border bg-card p-5 shadow-glow">
        <div>
          <Label htmlFor="app-image">Image</Label>
          <Input
            id="app-image"
            className="font-mono"
            placeholder="nginx:1.29"
            autoComplete="off"
            spellCheck={false}
            value={image}
            onChange={(event) => setImage(event.target.value)}
          />
          <p className="mt-1 text-xs text-muted-foreground">
            From Docker Hub, GitHub or another public registry. An image you push to{" "}
            <Link className="underline" to={`/organizations/${organizationId}/images`}>
              your own registry
            </Link>{" "}
            becomes an app by itself.
          </p>
        </div>
        {checksQuery.isFetching && !check && image.trim() && (
          <p className="text-sm text-muted-foreground">Looking up the image…</p>
        )}
        <ImageChecks
          checks={checksQuery.data}
          images={[{ image, mounted }]}
          onKeepFolder={(_, path) => {
            const taken = settings.volumes.split("\n").map((line) => line.split(":")[0]);
            const volume = `${volumeNameFor(path, taken)}:${path}`;
            const volumes = [settings.volumes.trim(), volume].filter(Boolean).join("\n");
            setSettings({ ...settings, volumes });
          }}
        />
        <div className="grid gap-3 sm:grid-cols-2">
          <div>
            <Label htmlFor="app-name">Name</Label>
            <Input
              id="app-name"
              value={typedName ?? suggested.name}
              onChange={(event) => setName(event.target.value)}
            />
          </div>
          <div>
            <Label htmlFor="app-version">Version</Label>
            <Input
              id="app-version"
              value={typedVersion ?? version}
              onChange={(event) => setVersion(event.target.value)}
            />
          </div>
        </div>
      </div>

      <div className="space-y-5 rounded-lg border border-border bg-card p-5 shadow-glow">
        {closedPorts.length > 0 && (
          <div className="flex flex-wrap items-center gap-2 text-sm">
            <span>The app listens on port</span>
            {closedPorts.map((port) => (
              <Button
                key={port}
                type="button"
                size="sm"
                variant="outline"
                aria-label={`Open port ${port} on the device`}
                onClick={() =>
                  setSettings({
                    ...settings,
                    ports: [
                      ...settings.ports,
                      { host: freeDevicePort(port, settings.ports), container: port },
                    ],
                  })
                }
              >
                {port}, open it
              </Button>
            ))}
          </div>
        )}
        <WorkloadSettingsFields
          kind="docker"
          idPrefix="app"
          value={settings}
          onChange={setSettings}
          showEnvironment={false}
        />
        <fieldset className="space-y-2">
          <legend className="text-sm font-medium">Variables</legend>
          {variables.map((variable, index) => (
            <div key={index} className="flex flex-wrap items-center gap-2">
              <Input
                aria-label={`Variable ${index + 1} name`}
                className="w-48 font-mono"
                placeholder="NAME"
                value={variable.name}
                onChange={(event) => {
                  const typed = event.target.value.trim();
                  setVariable(index, {
                    name: typed,
                    asked: variable.asked || looksSecret(typed),
                  });
                }}
              />
              <Input
                aria-label={`Variable ${index + 1} value`}
                className="min-w-40 flex-1"
                disabled={variable.asked && looksSecret(variable.name)}
                placeholder={
                  !variable.asked
                    ? "value"
                    : looksSecret(variable.name)
                      ? "asked for"
                      : "suggestion"
                }
                value={variable.asked && looksSecret(variable.name) ? "" : variable.value}
                onChange={(event) => setVariable(index, { value: event.target.value })}
              />
              <label className="flex items-center gap-1 text-xs">
                <input
                  type="checkbox"
                  checked={variable.asked}
                  onChange={(event) => setVariable(index, { asked: event.target.checked })}
                />
                Ask with every Deploy
              </label>
              <Button
                type="button"
                variant="ghost"
                size="sm"
                aria-label={`Remove variable ${index + 1}`}
                onClick={() => setVariables(variables.filter((_, at) => at !== index))}
              >
                ✕
              </Button>
            </div>
          ))}
          <Button
            type="button"
            variant="secondary"
            size="sm"
            onClick={() => setVariables([...variables, { name: "", value: "", asked: false }])}
          >
            Add variable
          </Button>
          {readableSecret(variables) && (
            <p className="text-sm text-muted-foreground">⚠ {readableSecret(variables)}</p>
          )}
        </fieldset>
        {(typesQuery.data ?? []).length > 0 && (
          <DeviceTypeChecklist
            deviceTypes={typesQuery.data ?? []}
            selected={deviceTypeIds}
            onChange={setDeviceTypeIds}
          />
        )}
      </div>

      {(error ?? problem) && (
        <p role="alert" className="rounded-md bg-ember px-2 py-1 text-sm font-medium text-midnight">
          {error ?? problem}
        </p>
      )}
      {hub.field}
      <div className="flex flex-wrap gap-2">
        <Button type="submit" disabled={!canSave}>
          {saving ? "Saving…" : "Save app"}
        </Button>
        {canDeploy && (
          <Button
            type="button"
            variant="secondary"
            disabled={!canSave}
            onClick={() => void onSave(true)}
          >
            Save and try on a device
          </Button>
        )}
      </div>
      <p className="text-xs text-muted-foreground">
        README, icon and nicer names for the settings can be added on the app&apos;s page.
      </p>
    </form>
  );
}
