import { FormEvent, useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";

import {
  getDeployment,
  getDevice,
  getDeviceType,
  listDevices,
  listEndpoints,
  redeployApp,
  runApp,
  type AppRun,
  type DeployedApp,
  type ApplicationEndpoint,
} from "@/api/fleet";
import { ApiError } from "@/api/http";
import { getRegistry, listImages, listImageTags } from "@/api/registry";
import { hostAccessProblem } from "@/components/apps/hostAccess";
import { endpointOfWorkload } from "@/components/deployments/ports";
import { AppAddressPicker } from "@/components/fleet/AppAddressPicker";
import { httpsMessage, httpsPending } from "@/components/fleet/httpsStatus";
import { stackHostAccess } from "@/components/fleet/StackHostAccessCard";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { WorkloadSettingsFields } from "@/components/workloads/WorkloadSettingsFields";
import {
  firstProblem,
  workloadFields,
  workloadOptions,
  workloadProblems,
  workloadSettingsFrom,
  type WorkloadSettings,
} from "@/components/workloads/workloadSettings";

const POLL_MS = 2000;
const DOCKER = workloadOptions("docker");
const selectClass = "h-10 w-full rounded-md border border-border bg-background px-3 text-sm";

type RunAppSheetProps = {
  token: string;
  organizationId: string;
  /** Fixed device; otherwise the user chooses one. */
  deviceId?: string;
  /** Fixed image of the organization's registry, such as web:1.0; otherwise the user chooses one. */
  image?: string;
  /** An app of the device to change; its name and public address stay. */
  app?: DeployedApp;
  canPublish: boolean;
  onClose: () => void;
};

function defaultName(image: string): string {
  return (image.split("@")[0].split("/").pop() ?? "")
    .split(":")[0]
    .toLowerCase()
    .replace(/[^a-z0-9_.-]+/g, "-");
}

function ImageField({
  token,
  organizationId,
  value,
  onChange,
}: {
  token: string;
  organizationId: string;
  value: string;
  onChange: (value: string) => void;
}) {
  const [repository, setRepository] = useState("");
  const images = useQuery({
    queryKey: ["images", organizationId, "", 1, 100, token],
    queryFn: () => listImages(token, organizationId, { page_size: 100 }),
  });
  const tags = useQuery({
    queryKey: ["image-tags", organizationId, repository, 1, 100, token],
    queryFn: () => listImageTags(token, organizationId, repository, 1, 100),
    enabled: Boolean(repository),
  });
  const newest = tags.data?.items[0]?.tag;
  useEffect(() => {
    // The newest tag, until the user chooses one.
    if (repository && newest && !value.startsWith(`${repository}:`)) {
      onChange(`${repository}:${newest}`);
    }
  }, [repository, newest, value, onChange]);

  return (
    <div className="grid gap-3 sm:grid-cols-2">
      <div>
        <Label htmlFor="run-repository">Image</Label>
        <select
          id="run-repository"
          className={selectClass}
          value={repository}
          onChange={(event) => {
            setRepository(event.target.value);
            onChange("");
          }}
          required
        >
          <option value="">Choose an image</option>
          {(images.data?.items ?? []).map((item) => (
            <option key={item.repository}>{item.repository}</option>
          ))}
        </select>
      </div>
      <div>
        <Label htmlFor="run-tag">Tag</Label>
        <select
          id="run-tag"
          className={selectClass}
          value={value.slice(repository.length + 1)}
          disabled={!repository}
          onChange={(event) => onChange(`${repository}:${event.target.value}`)}
          required
        >
          {(tags.data?.items ?? []).map((item) => (
            <option key={item.tag}>{item.tag}</option>
          ))}
        </select>
      </div>
      {images.isSuccess && images.data.total === 0 && (
        <p className="text-xs text-muted-foreground sm:col-span-2">
          No images yet.{" "}
          <Link
            className="text-link hover:underline"
            to={`/organizations/${organizationId}/images`}
          >
            Push one first
          </Link>
          .
        </p>
      )}
    </div>
  );
}

/** What the Deploy of one device says, in the words of the sheet. */
export function runState(device: { status: string; health: string | null } | undefined): {
  label: string;
  done: boolean;
  failed: boolean;
} {
  const state = (label: string, done = false, failed = false) => ({ label, done, failed });
  switch (device?.status) {
    case "succeeded":
      if (device.health === "healthy") return state("Healthy", true);
      if (device.health === "unhealthy") return state("Failed", true, true);
      return state("Starting");
    case "updating":
      return state("Pulling and starting");
    case "failed":
      return state("Failed", true, true);
    case "skipped":
      return state("Skipped", true, true);
    case "cancelled":
      return state("Cancelled", true, true);
    default:
      return state("Waiting for the device");
  }
}

function RunProgress({
  token,
  organizationId,
  deviceId,
  run,
  published,
  onClose,
}: {
  token: string;
  organizationId: string;
  deviceId: string;
  run: AppRun;
  published: boolean;
  onClose: () => void;
}) {
  const deployment = useQuery({
    queryKey: ["deployment", organizationId, run.deployment.id, token],
    queryFn: () => getDeployment(token, organizationId, run.deployment.id),
    initialData: run.deployment,
    refetchInterval: (query) => (runState(query.state.data?.devices?.[0]).done ? false : POLL_MS),
  });
  const device = deployment.data.devices?.[0];
  const state = runState(device);
  const isThisApp = (item: ApplicationEndpoint) => item.workload_key === run.workload_key;
  const endpoints = useQuery({
    queryKey: ["endpoints", organizationId, deviceId, token],
    queryFn: () => listEndpoints(token, organizationId, deviceId),
    enabled: published && state.done && !state.failed,
    refetchInterval: (query) => {
      const shown = query.state.data?.find(isThisApp);
      return shown?.availability === "ready" && !httpsPending(shown) ? false : POLL_MS;
    },
  });
  const endpoint = endpoints.data?.find(isThisApp);

  return (
    <div className="space-y-4">
      <p role="status" className="text-lg font-medium">
        {state.label}
        {!state.done && "…"}
      </p>
      {device?.last_error && (
        <p role="alert" className="break-words rounded-md bg-ember px-2 py-1 text-sm text-midnight">
          {device.last_error}
        </p>
      )}
      {published && state.done && !state.failed && endpoint?.availability !== "ready" && (
        <p className="text-sm text-muted-foreground">The public address is being prepared…</p>
      )}
      {endpoint?.availability === "ready" && httpsPending(endpoint) && (
        <p className="text-sm text-muted-foreground">{httpsMessage(endpoint)}</p>
      )}
      <div className="flex flex-wrap gap-2">
        {endpoint?.availability === "ready" && !httpsPending(endpoint) && (
          <Button asChild>
            <a href={endpoint.public_url} target="_blank" rel="noreferrer">
              Open URL
            </a>
          </Button>
        )}
        <Button variant="secondary" asChild>
          <Link to={`/organizations/${organizationId}/deployments/${run.deployment.id}`}>
            View Deploy
          </Link>
        </Button>
        <Button variant="ghost" onClick={onClose}>
          Close
        </Button>
      </div>
    </div>
  );
}

export function RunAppSheet({
  token,
  organizationId,
  deviceId: fixedDevice,
  image: chosenImage,
  app,
  canPublish,
  onClose,
}: RunAppSheetProps) {
  const fixedImage = chosenImage ?? app?.spec.image;
  const queryClient = useQueryClient();
  const [deviceId, setDeviceId] = useState(fixedDevice ?? "");
  const [source, setSource] = useState<"meteorcloud" | "public">("meteorcloud");
  const [image, setImage] = useState(fixedImage ?? "");
  const [editedName, setEditedName] = useState<string | null>(null);
  const [settings, setSettings] = useState<WorkloadSettings>(() =>
    // A new app starts with one port; an app keeps its own settings and stored secrets.
    app
      ? workloadSettingsFrom(app.spec, app.spec.secret_env ?? [])
      : workloadSettingsFrom({ ports: ["8080:8080"] }),
  );
  const [publish, setPublish] = useState(false);
  const [hostname, setHostname] = useState<string | null>(null);
  const [run, setRun] = useState<AppRun | null>(null);

  const registry = useQuery({
    queryKey: ["registry", organizationId, token],
    queryFn: () => getRegistry(token, organizationId),
  });
  const devices = useQuery({
    queryKey: ["devices", organizationId, "run-app", token],
    queryFn: () => listDevices(token, organizationId, { page_size: 100 }),
    enabled: !fixedDevice,
  });
  const ownRegistry = Boolean(registry.data?.enabled);
  const fromRegistry = app
    ? app.spec.registry === "meteorcloud"
    : Boolean(fixedImage) || (ownRegistry && source === "meteorcloud");
  const name = app?.workload_key ?? editedName ?? defaultName(image);
  // An app deployed from an artifact may use other port forms (127.0.0.1:80, 53/udp); they are sent as they are.
  const problem = firstProblem(workloadProblems(settings, DOCKER, app?.spec.ports ?? []));
  const { fields, secrets } = workloadFields(settings);
  const hostAccess = {
    devices: fields.devices,
    binds: fields.binds,
    privileged: fields.privileged,
  };
  const usesDevice =
    hostAccess.devices.length > 0 || hostAccess.binds.length > 0 || hostAccess.privileged;
  // The device's type must allow what the app uses of the device; the server checks it again.
  const target = useQuery({
    queryKey: ["device", organizationId, deviceId, token],
    queryFn: () => getDevice(token, organizationId, deviceId),
    enabled: Boolean(deviceId) && usesDevice,
  });
  const typeId = target.data?.device_type_id ?? null;
  const deviceType = useQuery({
    queryKey: ["device-type", organizationId, typeId, token],
    queryFn: () => getDeviceType(token, organizationId, typeId as string),
    enabled: usesDevice && Boolean(typeId),
  });
  const notAllowed = !usesDevice
    ? null
    : target.isSuccess && !typeId
      ? hostAccessProblem(hostAccess, null, null)
      : deviceType.isSuccess
        ? hostAccessProblem(hostAccess, stackHostAccess(deviceType.data), deviceType.data.name)
        : null;
  // An app that ran here before (an uninstall keeps its address) gets the same address again.
  const endpoints = useQuery({
    queryKey: ["endpoints", organizationId, deviceId, "run-app", token],
    queryFn: () => listEndpoints(token, organizationId, deviceId),
    enabled: publish && Boolean(deviceId),
  });
  const current = endpointOfWorkload(name, endpoints.data ?? []);
  const address = current?.hostname ?? hostname;
  const ready =
    Boolean(deviceId && image.trim() && name) &&
    registry.isSuccess &&
    !problem &&
    !notAllowed &&
    (!publish || (endpoints.isSuccess && Boolean(address) && fields.ports.length > 0));

  const mutation = useMutation({
    mutationFn: () => {
      const appSettings = { image: image.trim(), ...fields };
      if (app) {
        const kept = new Set(settings.env.filter((row) => row.key && row.secret).map((r) => r.key));
        const removed = (app.spec.secret_env ?? []).filter((key) => !kept.has(key));
        return redeployApp(token, organizationId, deviceId, app.workload_key, {
          ...appSettings,
          secret_env: { ...secrets, ...Object.fromEntries(removed.map((key) => [key, null])) },
        });
      }
      return runApp(token, organizationId, deviceId, {
        ...appSettings,
        registry: fromRegistry ? "meteorcloud" : null,
        name,
        secret_env: secrets,
        endpoint: publish ? { hostname: address, port: Number(settings.ports[0].host) } : null,
      });
    },
    onSuccess: async (result) => {
      setRun(result);
      await queryClient.invalidateQueries({ queryKey: ["device-software", organizationId] });
      await queryClient.invalidateQueries({ queryKey: ["deployed-apps", organizationId] });
    },
  });

  function onSubmit(event: FormEvent) {
    event.preventDefault();
    mutation.mutate();
  }

  return (
    <div className="fixed inset-0 z-50 flex justify-end bg-black/40">
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="run-app-title"
        className="h-full w-full max-w-lg overflow-y-auto border-l border-border bg-card p-6 shadow-lg"
      >
        <div className="mb-4 flex items-start justify-between gap-3">
          <h2 id="run-app-title" className="text-xl font-semibold">
            {app ? `Edit ${app.workload_key}` : "Run an app"}
          </h2>
          <Button variant="ghost" size="sm" onClick={onClose} aria-label="Close">
            ✕
          </Button>
        </div>

        {run ? (
          <RunProgress
            token={token}
            organizationId={organizationId}
            deviceId={deviceId}
            run={run}
            published={publish}
            onClose={onClose}
          />
        ) : (
          <form className="space-y-5" onSubmit={onSubmit}>
            {app ? (
              <div>
                <Label htmlFor="run-image">Image</Label>
                <Input
                  id="run-image"
                  className="font-mono"
                  value={image}
                  onChange={(event) => setImage(event.target.value)}
                  required
                />
              </div>
            ) : fixedImage ? (
              <p className="break-all font-mono text-sm">{fixedImage}</p>
            ) : (
              <>
                {ownRegistry && (
                  <div>
                    <Label htmlFor="run-source">From</Label>
                    <select
                      id="run-source"
                      className={selectClass}
                      value={source}
                      onChange={(event) => {
                        setSource(event.target.value as typeof source);
                        setImage("");
                      }}
                    >
                      <option value="meteorcloud">This organization&apos;s images</option>
                      <option value="public">A public registry</option>
                    </select>
                  </div>
                )}
                {fromRegistry ? (
                  <ImageField
                    token={token}
                    organizationId={organizationId}
                    value={image}
                    onChange={setImage}
                  />
                ) : (
                  <div>
                    <Label htmlFor="run-image">Image</Label>
                    <Input
                      id="run-image"
                      placeholder="nginx:1.27"
                      value={image}
                      onChange={(event) => setImage(event.target.value)}
                      required
                    />
                  </div>
                )}
              </>
            )}

            {!fixedDevice && (
              <div>
                <Label htmlFor="run-device">Device</Label>
                <select
                  id="run-device"
                  className={selectClass}
                  value={deviceId}
                  onChange={(event) => {
                    setDeviceId(event.target.value);
                    setHostname(null);
                  }}
                  required
                >
                  <option value="">Choose a device</option>
                  {(devices.data?.items ?? []).map((device) => (
                    <option key={device.id} value={device.id}>
                      {device.name} ({device.status})
                    </option>
                  ))}
                </select>
              </div>
            )}

            <div>
              <Label htmlFor="run-name">Name</Label>
              <Input
                id="run-name"
                value={name}
                maxLength={63}
                disabled={Boolean(app)}
                onChange={(event) => setEditedName(event.target.value)}
                required
              />
            </div>

            <WorkloadSettingsFields
              kind="docker"
              idPrefix="run"
              value={settings}
              onChange={setSettings}
              knownPorts={app?.spec.ports ?? []}
              hostAccessProblem={notAllowed}
            />

            {canPublish && !app && (
              <div className="space-y-2">
                <label className="flex items-center gap-2 text-sm font-medium">
                  <input
                    type="checkbox"
                    checked={publish}
                    disabled={!deviceId || settings.ports.length === 0}
                    onChange={(event) => setPublish(event.target.checked)}
                  />
                  Public URL
                </label>
                {publish && endpoints.isError && (
                  <p className="text-xs text-destructive">
                    Could not load this device&apos;s addresses. Try again.
                  </p>
                )}
                {publish &&
                  endpoints.isSuccess &&
                  (current ? (
                    <p className="text-xs text-muted-foreground">
                      This app already has the address <strong>{current.hostname}</strong> on this
                      device and keeps it.
                    </p>
                  ) : (
                    <AppAddressPicker
                      token={token}
                      organizationId={organizationId}
                      deviceId={deviceId}
                      appName={name || "app"}
                      onChange={setHostname}
                    />
                  ))}
              </div>
            )}

            {mutation.isError && (
              <p role="alert" className="rounded-md bg-ember px-2 py-1 text-sm text-midnight">
                {mutation.error instanceof ApiError
                  ? mutation.error.message
                  : "Could not run the app."}
              </p>
            )}
            <Button type="submit" disabled={!ready || mutation.isPending}>
              {mutation.isPending ? "Starting…" : app ? "Redeploy" : "Run"}
            </Button>
          </form>
        )}
      </div>
    </div>
  );
}
