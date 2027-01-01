import { FormEvent, useEffect, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";

import { addDeviceGroupApp, suggestHostname } from "@/api/fleet";
import { ApiError } from "@/api/http";
import {
  installHubApp,
  previewHubApp,
  type HubAppDetail,
  type HubInstall,
  type HubInstalledDetail,
} from "@/api/hub";
import { HubDevicePicker, type HubTarget } from "@/components/hub/HubDevicePicker";
import { HubFormFields } from "@/components/hub/HubFormFields";
import { formPayload, initialValues, type FormValues } from "@/components/hub/hubForm";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Sheet } from "@/components/ui/sheet";

type Props = {
  token: string;
  organizationId: string;
  app: HubAppDetail;
  /** Titles of the catalog apps by slug, to name the required apps. */
  titles: Record<string, string>;
  deviceId?: string;
  /** Devices chosen at the start; they can be changed. */
  initialTargets?: HubTarget[];
  /** Change an installed app's settings: the form starts from them, on its device. */
  installed?: HubInstalledDetail;
  onClose: () => void;
};

/** The request was lost: the server may have ordered the install all the same. */
const NO_ANSWER =
  "No answer from the server. Look under “On your devices” on the MeteorHub page before you try again.";

/** What one device's install gave: its steps, or why it failed. */
type Outcome = { target: HubTarget; install?: HubInstall; error?: string };

function Steps({
  organizationId,
  install,
  titles,
}: {
  organizationId: string;
  install: HubInstall;
  titles: Record<string, string>;
}) {
  return (
    <>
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
              <span className="text-muted-foreground">Already installed or installing</span>
            )}
          </li>
        ))}
      </ul>
      {install.warnings.map((warning) => (
        <p key={warning} className="text-sm text-muted-foreground">
          {warning}
        </p>
      ))}
      {install.url && (
        <p className="break-all text-sm">
          Web address, once the app runs: <span className="font-medium">{install.url}</span>
        </p>
      )}
    </>
  );
}

function Result({
  organizationId,
  outcomes,
  titles,
  onRetry,
  onClose,
}: {
  organizationId: string;
  outcomes: Outcome[];
  titles: Record<string, string>;
  /** Back to the filled-in form, for the devices that did not accept. */
  onRetry: (targets: HubTarget[]) => void;
  onClose: () => void;
}) {
  const failed = outcomes.filter((outcome) => outcome.error);
  if (outcomes.length === 1 && outcomes[0].install) {
    return (
      <div className="space-y-4">
        <p className="text-sm">
          The device is installing the app. Each step is a deployment you can follow.
        </p>
        <Steps organizationId={organizationId} install={outcomes[0].install} titles={titles} />
        <Button onClick={onClose}>Done</Button>
      </div>
    );
  }
  return (
    <div className="space-y-4">
      <p className="text-sm">
        {outcomes.length - failed.length} of {outcomes.length} devices accepted the install.
        {failed.length > 0 ? " What happened is under each of the others." : ""}
      </p>
      <ul className="space-y-3">
        {outcomes.map((outcome) => (
          <li key={outcome.target.id} className="space-y-2">
            <p className="text-sm font-medium">{outcome.target.name}</p>
            {outcome.install ? (
              <Steps organizationId={organizationId} install={outcome.install} titles={titles} />
            ) : (
              <p className="rounded-md bg-ember px-2 py-1 text-sm font-medium text-midnight">
                {outcome.error}
              </p>
            )}
          </li>
        ))}
      </ul>
      <div className="flex gap-2">
        <Button onClick={onClose}>Done</Button>
        {failed.length > 0 && (
          <Button variant="secondary" onClick={() => onRetry(failed.map(({ target }) => target))}>
            Try the {failed.length === 1 ? "other one" : `other ${failed.length}`} again
          </Button>
        )}
      </div>
    </div>
  );
}

export function HubInstallSheet({
  token,
  organizationId,
  app,
  titles,
  deviceId: chosenDevice,
  initialTargets = [],
  installed,
  onClose,
}: Props) {
  const fixedDevice = installed?.device_id ?? chosenDevice;
  const kept = installed?.passwords_set ?? [];
  const queryClient = useQueryClient();
  const [targets, setTargets] = useState<HubTarget[]>(() =>
    fixedDevice ? [{ id: fixedDevice, name: installed?.device_name ?? "" }] : initialTargets,
  );
  const [values, setValues] = useState<FormValues>(() =>
    initialValues(app.form, installed?.values),
  );
  const [problem, setProblem] = useState<string | null>(null);
  // A web address for the app's page: on by default for apps with their own login.
  const [web, setWeb] = useState(() =>
    installed ? Boolean(installed.url) : Boolean(app.web && !app.web.default_off),
  );
  const [webChosen, setWebChosen] = useState(false);
  // Devices without a working address that the user wants one on.
  const [turnedOn, setTurnedOn] = useState<string[]>([]);
  // Only the name part of the address; null until the user types (then the server's default).
  const [name, setName] = useState<string | null>(null);

  // Groups whose devices were added: their list of apps gets this one too.
  const [saveToGroups, setSaveToGroups] = useState(true);
  const [notSaved, setNotSaved] = useState(false);
  const groupsAdded = new Set(targets.flatMap((target) => target.groupId ?? []));

  const ids = targets.map((target) => target.id);
  const single = targets.length === 1 ? targets[0].id : null;
  const fit = useQuery({
    queryKey: ["hub-preview", organizationId, app.slug, ids, token],
    queryFn: () => previewHubApp(token, organizationId, app.slug, ids),
    enabled: ids.length > 0,
  });
  const suggestion = useQuery({
    queryKey: ["hub-web-name", organizationId, app.slug, single, token],
    queryFn: () => suggestHostname(token, organizationId, single, app.slug),
    enabled: Boolean(app.web) && web,
  });
  const fits = fit.data?.devices ?? [];
  const ready = fits.filter((device) => device.can_install);
  const unfit = fits.filter((device) => !device.can_install);
  const reinstalled = fits.filter((device) => device.installed_version);
  const nameOfDevice = (id: string) =>
    fits.find((device) => device.device_id === id)?.device_name ??
    targets.find((target) => target.id === id)?.name ??
    id;

  // Set at once on the first click, before isPending re-renders: a double click sends one install.
  const sending = useRef(false);
  const closed = useRef(false);
  useEffect(() => {
    closed.current = false;
    return () => {
      closed.current = true;
    };
  }, []);
  /** Put the app on the list of each added group, from a device of it that got the app. */
  async function saveForGroups(outcomes: Outcome[]) {
    const saved = new Map<string, string>();
    for (const { target, install } of outcomes) {
      const deployment = install?.steps.find((step) => step.app === app.slug)?.deployment;
      if (target.groupId && deployment) saved.set(target.groupId, deployment.id);
    }
    const results = await Promise.allSettled(
      [...saved].map(([groupId, deploymentId]) =>
        addDeviceGroupApp(token, organizationId, groupId, deploymentId),
      ),
    );
    setNotSaved(results.some((result) => result.status === "rejected"));
  }

  const mutation = useMutation({
    mutationFn: async (payload: Record<string, unknown>): Promise<Outcome[]> => {
      const outcomes: Outcome[] = [];
      // One device after another: each install checks its own device and orders its own Deploys.
      for (const device of ready) {
        if (closed.current) break; // Closed: no more devices, their results would not be seen.
        const target: HubTarget = {
          id: device.device_id,
          name: device.device_name,
          groupId: targets.find((item) => item.id === device.device_id)?.groupId,
        };
        try {
          const install = await installHubApp(
            token,
            organizationId,
            app.slug,
            device.device_id,
            payload,
            // A ticked box nobody touched is left to the server: it keeps an address that is
            // on, gives a new app its default one, and never turns one back on.
            app.web && (webChosen || !web || name?.trim() || turnedOn.includes(device.device_id))
              ? { enabled: web, name: web && name !== null ? name : undefined }
              : undefined,
          );
          outcomes.push({ target, install });
        } catch (error) {
          if (ready.length === 1) throw error;
          outcomes.push({
            target,
            error: error instanceof ApiError ? error.message : NO_ANSWER,
          });
        }
      }
      if (saveToGroups) await saveForGroups(outcomes);
      return outcomes;
    },
    onSettled: () => {
      sending.current = false;
      // After an error too: some steps may be ordered already.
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
    if (web && name !== null && name.trim() && !/^[A-Za-z0-9][A-Za-z0-9-]*$/.test(name.trim())) {
      setProblem("Web address: use letters, digits and hyphens only.");
      return;
    }
    setProblem(null);
    if (sending.current) return;
    sending.current = true;
    mutation.mutate(result.values);
  }

  const error =
    problem ??
    (mutation.error instanceof ApiError
      ? mutation.error.message
      : mutation.error
        ? NO_ANSWER
        : null);
  const needed = app.requires_apps.map((slug) => titles[slug] ?? slug);
  const publicId = suggestion.data?.device_public_id;
  const off = ready.filter((device) => device.web_address_off);
  const staysOff =
    webChosen || name?.trim() ? [] : off.filter((device) => !turnedOn.includes(device.device_id));
  // A device already has the app or an address for it: left empty, that address stays.
  const keeping = Boolean(installed?.url) || reinstalled.length > 0 || off.length > 0;
  const shownName = name ?? (keeping ? "" : (suggestion.data?.name ?? app.slug));
  const suffix = `-${single && publicId ? publicId : "<device ID>"}.${suggestion.data?.apps_domain ?? "…"}`;
  const deviceTitle = installed?.device_name ?? (single ? nameOfDevice(single) : "");

  return (
    <Sheet
      title={installed ? `${app.title} on ${installed.device_name}` : `Install ${app.title}`}
      busy={mutation.isPending}
      onClose={onClose}
    >
      {mutation.data ? (
        <div className="space-y-4">
          {notSaved && (
            <p role="alert" className="text-sm text-destructive">
              The app could not be added to the group's apps. Add it on the Apps tab of the group.
            </p>
          )}
          <Result
            organizationId={organizationId}
            outcomes={mutation.data}
            titles={titles}
            onRetry={(devices) => {
              setTargets(devices);
              mutation.reset();
              void queryClient.invalidateQueries({ queryKey: ["hub-preview", organizationId] });
            }}
            onClose={onClose}
          />
        </div>
      ) : (
        <form className="space-y-5" onSubmit={onSubmit}>
          {!fixedDevice && (
            <HubDevicePicker
              token={token}
              organizationId={organizationId}
              selected={targets}
              onChange={setTargets}
            />
          )}
          {groupsAdded.size > 0 && (
            <label className="flex items-start gap-2 text-sm">
              <input
                type="checkbox"
                className="mt-1"
                checked={saveToGroups}
                onChange={(event) => setSaveToGroups(event.target.checked)}
              />
              <span>
                Add to the group's apps
                <span className="block text-xs text-muted-foreground">
                  A device that joins later shows this app as not installed, with a button to
                  install it.
                </span>
              </span>
            </label>
          )}
          {installed?.sync_status === "rolled_back" && (
            <p
              role="alert"
              className="rounded-md bg-ember px-2 py-1 text-sm font-medium text-midnight"
            >
              These settings did not start, so {installed.device_name} still runs the app with the
              earlier ones.
            </p>
          )}
          {fit.isError && (
            <div
              role="alert"
              className="flex items-center justify-between gap-2 rounded-md bg-ember px-2 py-1 text-sm font-medium text-midnight"
            >
              <span>
                {fit.error instanceof ApiError
                  ? fit.error.message
                  : "The devices could not be checked."}
              </span>
              <Button
                type="button"
                size="sm"
                variant="secondary"
                onClick={() => void fit.refetch()}
              >
                Try again
              </Button>
            </div>
          )}
          {unfit.length > 0 && (
            <div
              role="alert"
              className="space-y-1 rounded-md bg-ember px-2 py-1 text-sm font-medium text-midnight"
            >
              {unfit.length < fits.length && (
                <p>
                  {unfit.length === 1 ? "1 device is" : `${unfit.length} devices are`} left out:
                </p>
              )}
              {unfit.map((device) => (
                <p key={device.device_id}>{device.reason}</p>
              ))}
            </div>
          )}
          {app.variants.length > 1 &&
            ready
              .filter((device) => device.variant)
              .map((device) => (
                <p key={device.device_id} className="text-sm text-muted-foreground">
                  {device.device_name} gets the{" "}
                  <span className="font-medium">{device.variant}</span> build.
                </p>
              ))}
          {!installed &&
            reinstalled.map((device) => (
              <p key={device.device_id} className="text-sm text-muted-foreground">
                {device.device_name} already has version {device.installed_version}. Installing
                again replaces its settings.
              </p>
            ))}
          {needed.length > 0 && !installed && (
            <p className="text-sm text-muted-foreground">
              Also installs {needed.join(" and ")} on each device, when it does not have them.
            </p>
          )}

          <HubFormFields form={app.form} values={values} onChange={setValues} kept={kept} />

          {app.web && (
            <div className="space-y-2 rounded-md border border-border p-3">
              <label className="flex items-center gap-2 text-sm font-medium">
                <input
                  type="checkbox"
                  checked={web}
                  onChange={(event) => {
                    setWeb(event.target.checked);
                    setWebChosen(true);
                  }}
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
              {web && staysOff.length > 0 && (
                <p
                  className="text-xs"
                  title={staysOff.map((device) => device.device_name).join(", ")}
                >
                  No address now on{" "}
                  {staysOff.length > 3
                    ? `${staysOff.length} devices`
                    : staysOff.map((device) => device.device_name).join(", ")}
                  , and it stays that way.{" "}
                  <button
                    type="button"
                    className="text-primary underline"
                    onClick={() => setTurnedOn(off.map((device) => device.device_id))}
                  >
                    Turn it on
                  </button>
                </p>
              )}
              {web && (
                <div className="space-y-1">
                  <Label htmlFor="hub-web-name">Address</Label>
                  <div className="flex items-center gap-1 text-sm">
                    <span className="text-muted-foreground">https://</span>
                    <Input
                      id="hub-web-name"
                      className="max-w-56"
                      value={shownName}
                      placeholder={keeping ? (single ? "Unchanged" : "Automatic") : undefined}
                      onChange={(event) => setName(event.target.value)}
                    />
                    <span className="break-all text-muted-foreground">{suffix}</span>
                  </div>
                  <p className="text-xs text-muted-foreground">
                    Type only the name.{" "}
                    {keeping && single
                      ? `Left empty, it keeps ${installed?.url ?? "its current address"}. `
                      : ""}
                    {keeping && !single
                      ? `Left empty, a device keeps the address it has, and a new one starts with ${app.slug}. `
                      : ""}
                    {targets.length > 1 ? "Each device adds its own ID. " : ""}
                    The address forwards to port {app.web.port} on the device, through its tunnel:
                    no port forwarding on your router is needed.
                  </p>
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
              disabled={ready.length === 0 || fit.isFetching || mutation.isPending}
            >
              {mutation.isPending
                ? "Installing..."
                : installed
                  ? "Save and install"
                  : ready.length > 1
                    ? `Install on ${ready.length} devices`
                    : "Install"}
            </Button>
            <Button type="button" variant="secondary" onClick={onClose}>
              Cancel
            </Button>
          </div>
          {deviceTitle && !installed && ready.length === 1 && (
            <p className="text-xs text-muted-foreground">Installs on {deviceTitle}.</p>
          )}
          {mutation.isPending && ready.length > 1 && (
            <p className="text-xs text-muted-foreground">
              One device after another. Closing this stops before the next one.
            </p>
          )}
        </form>
      )}
    </Sheet>
  );
}
