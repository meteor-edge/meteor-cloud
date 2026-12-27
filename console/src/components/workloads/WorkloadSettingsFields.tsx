import { useState } from "react";

import type { WorkloadKind } from "@/api/fleet";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  usesAdvanced,
  workloadOptions,
  workloadProblems,
  type EnvRow,
  type PortRow,
  type WorkloadSettings,
} from "@/components/workloads/workloadSettings";

const AREA =
  "min-h-16 w-full rounded-md border border-border bg-background px-3 py-2 font-mono text-sm";
const hintClass = (problem: string | null) =>
  problem ? "text-xs text-destructive" : "text-xs text-muted-foreground";

type Props = {
  kind: WorkloadKind;
  /** Prefix of the fields' ids, unique on the page. */
  idPrefix: string;
  value: WorkloadSettings;
  onChange: (next: WorkloadSettings) => void;
  /** Ports kept as they are, in forms the rows do not check (127.0.0.1:80:80, 53/udp). */
  knownPorts?: string[];
  /** Why the target's device type does not allow the device access, shown under it. */
  hostAccessProblem?: string | null;
  /** Stored secrets stay: they cannot be removed nor made plain (a Deploy reuses all of them). */
  lockStoredSecrets?: boolean;
  /** Secret names a stack's Compose file needs. */
  requiredSecrets?: string[];
  /** Variables asked for elsewhere on the page (the app's labelled settings). */
  askedElsewhere?: string[];
  /** False when the page has its own fields for the variables. */
  showEnvironment?: boolean;
};

/**
 * The settings of a workload, by kind: a single container has ports, environment and secrets,
 * volumes, device access and limits; a stack has values for its ${NAME}s; a systemd service has
 * none of them (nothing is rendered). Used by Run an app and by the Deploy of an artifact.
 */
export function WorkloadSettingsFields({
  kind,
  idPrefix,
  value,
  onChange,
  knownPorts = [],
  hostAccessProblem = null,
  lockStoredSecrets = false,
  requiredSecrets = [],
  askedElsewhere = [],
  showEnvironment = true,
}: Props) {
  const options = workloadOptions(kind);
  const problems = workloadProblems(value, options, knownPorts);
  // Advanced starts open only when it is used.
  const [advancedOpen, setAdvancedOpen] = useState(() => usesAdvanced(value));
  // What blocks the form must stay in view.
  const advancedProblem = Boolean(
    problems.devices || problems.binds || problems.limits || hostAccessProblem,
  );
  // A variable whose name is being typed stays, also while the text is one asked for elsewhere.
  const [renaming, setRenaming] = useState<number | null>(null);
  const id = (field: string) => `${idPrefix}-${field}`;
  const set = (patch: Partial<WorkloadSettings>) => onChange({ ...value, ...patch });
  const setPort = (index: number, change: Partial<PortRow>) =>
    set({ ports: value.ports.map((port, i) => (i === index ? { ...port, ...change } : port)) });
  const setEnvRow = (index: number, change: Partial<EnvRow>) =>
    set({ env: value.env.map((row, i) => (i === index ? { ...row, ...change } : row)) });

  if (!options.ports && !options.env && !options.volumes) return null;

  return (
    <div className="space-y-5">
      {options.ports && (
        <fieldset className="space-y-2">
          <legend className="text-sm font-medium">Ports (device → container)</legend>
          {value.ports.map((port, index) => (
            <div key={index} className="flex items-center gap-2">
              <Input
                aria-label={`Device port ${index + 1}`}
                inputMode="numeric"
                value={port.host}
                onChange={(event) => setPort(index, { host: event.target.value.trim() })}
              />
              →
              <Input
                aria-label={`Container port ${index + 1}`}
                inputMode="numeric"
                value={port.container}
                onChange={(event) => setPort(index, { container: event.target.value.trim() })}
              />
              <Button
                type="button"
                variant="ghost"
                size="sm"
                aria-label={`Remove port ${index + 1}`}
                onClick={() => set({ ports: value.ports.filter((_, i) => i !== index) })}
              >
                Remove
              </Button>
            </div>
          ))}
          {problems.ports && <p className="text-xs text-destructive">{problems.ports}</p>}
          <Button
            type="button"
            variant="secondary"
            size="sm"
            onClick={() => set({ ports: [...value.ports, { host: "", container: "" }] })}
          >
            Add port
          </Button>
        </fieldset>
      )}

      {options.env && showEnvironment && (
        <fieldset className="space-y-2">
          <legend className="text-sm font-medium">Environment</legend>
          {kind === "docker_compose" && (
            <p className="text-xs text-muted-foreground">
              Values for the stack&apos;s <code>${"{NAME}"}</code>s.
              {requiredSecrets.length > 0 &&
                ` It needs a secret value for ${requiredSecrets.join(", ")}.`}
            </p>
          )}
          {value.env.map((row, index) => {
            if (askedElsewhere.includes(row.key) && renaming !== index) return null;
            const locked = lockStoredSecrets && row.stored === true;
            return (
              <div key={index} className="flex items-center gap-2">
                <Input
                  aria-label={`Variable ${index + 1} name`}
                  placeholder="NAME"
                  value={row.key}
                  disabled={locked}
                  onFocus={() => setRenaming(index)}
                  onBlur={() => setRenaming(null)}
                  onChange={(event) => setEnvRow(index, { key: event.target.value.trim() })}
                />
                <Input
                  aria-label={`Variable ${index + 1} value`}
                  type={row.secret ? "password" : "text"}
                  placeholder={row.stored ? "unchanged" : undefined}
                  autoComplete="off"
                  value={row.value}
                  onChange={(event) => setEnvRow(index, { value: event.target.value })}
                />
                {options.secrets && (
                  <label className="flex items-center gap-1 text-xs">
                    <input
                      type="checkbox"
                      aria-label={`Variable ${index + 1} is secret`}
                      checked={row.secret}
                      disabled={locked}
                      onChange={(event) =>
                        setEnvRow(index, {
                          secret: event.target.checked,
                          // A stored value never comes back to the browser.
                          ...(row.stored ? { stored: false } : {}),
                        })
                      }
                    />
                    Secret
                  </label>
                )}
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  aria-label={`Remove variable ${index + 1}`}
                  disabled={locked}
                  onClick={() => set({ env: value.env.filter((_, i) => i !== index) })}
                >
                  ✕
                </Button>
              </div>
            );
          })}
          {problems.env && <p className="text-xs text-destructive">{problems.env}</p>}
          <Button
            type="button"
            variant="secondary"
            size="sm"
            onClick={() =>
              set({ env: [...value.env, { key: "", value: "", secret: options.secrets }] })
            }
          >
            Add variable
          </Button>
          {value.env.length > 0 && (
            <p className="text-xs text-muted-foreground">
              Secret values are stored encrypted and never shown again. Other values can be read by
              everyone who can see deployments.
            </p>
          )}
        </fieldset>
      )}

      {options.volumes && (
        <div>
          <Label htmlFor={id("volumes")}>Volumes</Label>
          <textarea
            id={id("volumes")}
            className={AREA}
            placeholder="data:/var/lib/app"
            value={value.volumes}
            onChange={(event) => set({ volumes: event.target.value })}
          />
          <p className={hintClass(problems.volumes)}>
            {problems.volumes ??
              "One per line: name:/path in the container, :ro for read-only. Volumes keep their data when the app is updated or removed. Paths on the device go in Host paths."}
          </p>
        </div>
      )}

      {(options.hostAccess || options.limits) && (
        <details
          className="rounded-md border border-border p-3"
          open={advancedOpen || advancedProblem}
          onToggle={(event) => {
            const { open } = event.currentTarget;
            // React would not set open again (its value did not change): reopen here.
            if (!open && advancedProblem) event.currentTarget.open = true;
            else setAdvancedOpen(open);
          }}
        >
          <summary className="cursor-pointer text-sm font-medium">Advanced</summary>
          <div className="mt-3 space-y-5">
            {options.hostAccess && (
              <fieldset className="space-y-3">
                <legend className="text-sm font-medium">Device access</legend>
                <p className="text-xs text-muted-foreground">
                  For hardware such as a camera. The device&apos;s type must allow each of these in
                  its Host access settings.
                </p>
                <div>
                  <Label htmlFor={id("devices")}>Devices</Label>
                  <textarea
                    id={id("devices")}
                    className={AREA}
                    placeholder={"/dev/video0\n/dev/video1"}
                    value={value.devices}
                    onChange={(event) => set({ devices: event.target.value })}
                  />
                  <p className={hintClass(problems.devices)}>
                    {problems.devices ??
                      "One per line: /dev/name, or /dev/name:/dev/name-in-container[:rwm]."}
                  </p>
                </div>
                <div>
                  <Label htmlFor={id("binds")}>Host paths</Label>
                  <textarea
                    id={id("binds")}
                    className={AREA}
                    placeholder="/run/udev:/run/udev:ro"
                    value={value.binds}
                    onChange={(event) => set({ binds: event.target.value })}
                  />
                  <p className={hintClass(problems.binds)}>
                    {problems.binds ??
                      "One per line: /path/on/device:/path/in/container, :ro for read-only."}
                  </p>
                </div>
                <label className="flex items-center gap-2 text-sm">
                  <input
                    type="checkbox"
                    checked={value.privileged}
                    onChange={(event) => set({ privileged: event.target.checked })}
                  />
                  Privileged (full access to the device)
                </label>
                {hostAccessProblem && (
                  <p role="alert" className="rounded-md bg-ember px-2 py-1 text-sm text-midnight">
                    {hostAccessProblem}
                  </p>
                )}
              </fieldset>
            )}

            {options.limits && (
              <div>
                <div className="grid gap-3 sm:grid-cols-2">
                  <div>
                    <Label htmlFor={id("memory")}>Memory limit (MB)</Label>
                    <Input
                      id={id("memory")}
                      inputMode="numeric"
                      placeholder="No limit"
                      value={value.memory}
                      onChange={(event) => set({ memory: event.target.value.trim() })}
                    />
                  </div>
                  <div>
                    <Label htmlFor={id("cpus")}>CPU limit</Label>
                    <Input
                      id={id("cpus")}
                      inputMode="decimal"
                      placeholder="No limit"
                      value={value.cpus}
                      onChange={(event) => set({ cpus: event.target.value.trim() })}
                    />
                  </div>
                </div>
                {problems.limits && (
                  <p className="mt-1 text-xs text-destructive">{problems.limits}</p>
                )}
              </div>
            )}
          </div>
        </details>
      )}
    </div>
  );
}
