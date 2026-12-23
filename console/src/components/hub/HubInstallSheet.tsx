import { FormEvent, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";

import { listDevices } from "@/api/fleet";
import { ApiError } from "@/api/http";
import {
  installHubApp,
  previewHubApp,
  type HubAppDetail,
  type HubInstall,
  type HubInstalledDetail,
} from "@/api/hub";
import { HubFormFields } from "@/components/hub/HubFormFields";
import { formPayload, initialValues, type FormValues } from "@/components/hub/hubForm";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

const selectClass = "h-10 w-full rounded-md border border-border bg-background px-3 text-sm";

type Props = {
  token: string;
  organizationId: string;
  app: HubAppDetail;
  /** Titles of the catalog apps by slug, to name the required apps. */
  titles: Record<string, string>;
  deviceId?: string;
  /** Change an installed app's settings: the form starts from them, on its device. */
  installed?: HubInstalledDetail;
  onClose: () => void;
};

function Result({
  organizationId,
  install,
  titles,
  onClose,
}: {
  organizationId: string;
  install: HubInstall;
  titles: Record<string, string>;
  onClose: () => void;
}) {
  return (
    <div className="space-y-4">
      <p className="text-sm">
        The device is installing the app. Each step is a deployment you can follow.
      </p>
      <ul className="space-y-2">
        {install.steps.map((step) => (
          <li
            key={step.app}
            className="flex items-center justify-between gap-3 rounded-md border border-border p-3 text-sm"
          >
            <span>
              <span className="font-medium">{titles[step.app] ?? step.app}</span>{" "}
              <span className="text-muted-foreground">{step.version}</span>
            </span>
            {step.deployment ? (
              <Link
                className="text-primary underline"
                to={`/organizations/${organizationId}/deployments/${step.deployment.id}`}
              >
                Installing
              </Link>
            ) : (
              <span className="text-muted-foreground">Already on the device</span>
            )}
          </li>
        ))}
      </ul>
      {install.warnings.map((warning) => (
        <p key={warning} className="text-sm text-muted-foreground">
          {warning}
        </p>
      ))}
      <Button onClick={onClose}>Done</Button>
    </div>
  );
}

export function HubInstallSheet({
  token,
  organizationId,
  app,
  titles,
  deviceId: chosenDevice,
  installed,
  onClose,
}: Props) {
  const fixedDevice = installed?.device_id ?? chosenDevice;
  const kept = installed?.passwords_set ?? [];
  const queryClient = useQueryClient();
  const [deviceId, setDeviceId] = useState(fixedDevice ?? "");
  const [values, setValues] = useState<FormValues>(() =>
    initialValues(app.form, installed?.values),
  );
  const [problem, setProblem] = useState<string | null>(null);
  const [search, setSearch] = useState("");
  // A web address for the app's page: on by default for apps with their own login.
  const [web, setWeb] = useState(() =>
    installed ? Boolean(installed.url) : Boolean(app.web && !app.web.default_off),
  );
  const [hostname, setHostname] = useState(() =>
    installed?.url ? installed.url.replace(/^https?:\/\//, "") : "",
  );

  const devices = useQuery({
    queryKey: ["devices", organizationId, "hub-install", search, token],
    queryFn: () =>
      listDevices(token, organizationId, {
        page_size: 100,
        sort: "name",
        order: "asc",
        search: search.trim() || undefined,
      }),
    enabled: !fixedDevice,
  });
  const fit = useQuery({
    queryKey: ["hub-preview", organizationId, app.slug, deviceId, token],
    queryFn: () => previewHubApp(token, organizationId, app.slug, [deviceId]),
    enabled: Boolean(deviceId),
  });
  const device = fit.data?.devices[0];
  const mutation = useMutation({
    mutationFn: (payload: Record<string, unknown>) =>
      installHubApp(
        token,
        organizationId,
        app.slug,
        deviceId,
        payload,
        app.web ? { enabled: web, hostname: web ? hostname : undefined } : undefined,
      ),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["hub-installed", organizationId] });
    },
  });

  function onSubmit(event: FormEvent) {
    event.preventDefault();
    const result = formPayload(app.form, values, kept);
    if ("problem" in result) {
      setProblem(result.problem);
      return;
    }
    setProblem(null);
    mutation.mutate(result.values);
  }

  const error =
    problem ??
    (mutation.error instanceof ApiError
      ? mutation.error.message
      : mutation.error
        ? "The install failed."
        : null);
  const needed = app.requires_apps.map((slug) => titles[slug] ?? slug);

  return (
    <div className="fixed inset-0 z-50 flex justify-end bg-black/40">
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="hub-install-title"
        className="h-full w-full max-w-3xl overflow-y-auto border-l border-border bg-card p-6 shadow-lg"
      >
        <div className="mb-4 flex items-start justify-between gap-3">
          <h2 id="hub-install-title" className="text-xl font-semibold">
            {installed ? `${app.title} on ${installed.device_name}` : `Install ${app.title}`}
          </h2>
          <Button variant="ghost" size="sm" onClick={onClose} aria-label="Close">
            ✕
          </Button>
        </div>

        {mutation.data ? (
          <Result
            organizationId={organizationId}
            install={mutation.data}
            titles={titles}
            onClose={onClose}
          />
        ) : (
          <form className="space-y-5" onSubmit={onSubmit}>
            {!fixedDevice && (
              <div className="space-y-1">
                <Label htmlFor="hub-device">Device</Label>
                {(devices.data?.total ?? 0) > (devices.data?.items.length ?? 0) || search ? (
                  <Input
                    aria-label="Find a device"
                    placeholder="Find a device by name"
                    value={search}
                    onChange={(event) => setSearch(event.target.value)}
                  />
                ) : null}
                <select
                  id="hub-device"
                  className={selectClass}
                  value={deviceId}
                  onChange={(event) => setDeviceId(event.target.value)}
                  required
                >
                  <option value="">Choose a device</option>
                  {deviceId && !devices.data?.items.some((item) => item.id === deviceId) && (
                    <option value={deviceId}>{device?.device_name ?? "The chosen device"}</option>
                  )}
                  {devices.data?.items.map((item) => (
                    <option key={item.id} value={item.id}>
                      {item.name}
                    </option>
                  ))}
                </select>
              </div>
            )}
            {device && !device.can_install && (
              <p
                role="alert"
                className="rounded-md bg-ember px-2 py-1 text-sm font-medium text-midnight"
              >
                {device.reason}
              </p>
            )}
            {device?.can_install && device.variant && app.variants.length > 1 && (
              <p className="text-sm text-muted-foreground">
                {device.device_name} gets the <span className="font-medium">{device.variant}</span>{" "}
                build.
              </p>
            )}
            {device?.installed_version && !installed && (
              <p className="text-sm text-muted-foreground">
                {device.device_name} runs version {device.installed_version}. Installing again
                replaces its settings.
              </p>
            )}
            {needed.length > 0 && !installed && (
              <p className="text-sm text-muted-foreground">
                Also installs {needed.join(" and ")} on the device, when it does not have them.
              </p>
            )}

            <HubFormFields form={app.form} values={values} onChange={setValues} kept={kept} />

            {app.web && (
              <div className="space-y-2 rounded-md border border-border p-3">
                <label className="flex items-center gap-2 text-sm font-medium">
                  <input
                    type="checkbox"
                    checked={web}
                    onChange={(event) => setWeb(event.target.checked)}
                  />
                  Give it a web address
                </label>
                <p className="text-xs text-muted-foreground">
                  {app.web.label} from anywhere, over the device's secure tunnel.{" "}
                  {app.web.login === "app"
                    ? "The app asks for its own login."
                    : "The page has no login of its own: anyone with the address can open it."}
                  {installed?.url && !web
                    ? " The current address stays; remove it on the Endpoints page."
                    : ""}
                </p>
                {web && (
                  <div className="space-y-1">
                    <Label htmlFor="hub-web-hostname">Address (optional)</Label>
                    <Input
                      id="hub-web-hostname"
                      value={hostname}
                      placeholder="Suggested: the app's name and the device's public ID"
                      onChange={(event) => setHostname(event.target.value)}
                    />
                  </div>
                )}
              </div>
            )}

            {error && (
              <p
                role="alert"
                className="rounded-md bg-ember px-2 py-1 text-sm font-medium text-midnight"
              >
                {error}
              </p>
            )}
            <div className="flex gap-2">
              <Button
                type="submit"
                disabled={!deviceId || mutation.isPending || device?.can_install === false}
              >
                {mutation.isPending ? "Installing..." : installed ? "Save and install" : "Install"}
              </Button>
              <Button type="button" variant="secondary" onClick={onClose}>
                Cancel
              </Button>
            </div>
          </form>
        )}
      </div>
    </div>
  );
}
