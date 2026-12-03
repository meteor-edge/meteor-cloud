import { useEffect, useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  quoteCommandWord,
  splitCommand,
  type DependsOnCondition,
  type RestartPolicy,
  type StackService,
} from "@/lib/stackCompose";

const FIELD = "mt-1 w-full rounded-md border border-input bg-field p-2 font-mono text-sm";
const SELECT = "h-10 rounded-md border border-input bg-field px-3 text-sm text-foreground";

/** A textarea that keeps what is typed (blank lines included) and reports the parsed value. */
function TextField<T>({
  id,
  label,
  hint,
  value,
  format,
  parse,
  onChange,
  placeholder,
  rows = 2,
}: {
  id: string;
  label: string;
  hint?: string;
  value: T;
  format: (value: T) => string;
  parse: (text: string) => T;
  onChange: (value: T) => void;
  placeholder?: string;
  rows?: number;
}) {
  const [text, setText] = useState(() => format(value));
  useEffect(() => {
    // Changed elsewhere (the YAML tab): show it, unless it is what the text already says.
    if (format(parse(text)) !== format(value)) setText(format(value));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [value]);
  return (
    <div>
      <Label htmlFor={id}>{label}</Label>
      <textarea
        id={id}
        rows={rows}
        className={FIELD}
        placeholder={placeholder}
        value={text}
        onChange={(event) => {
          setText(event.target.value);
          onChange(parse(event.target.value));
        }}
      />
      {hint && <p className="mt-1 text-xs text-muted-foreground">{hint}</p>}
    </div>
  );
}

const lines = (text: string) =>
  text
    .split("\n")
    .map((line) => line.trim())
    .filter(Boolean);
const joinLines = (value: string[] | undefined) => (value ?? []).join("\n");

function parseEnv(text: string): Record<string, string> {
  const env: Record<string, string> = {};
  for (const line of text.split("\n")) {
    const trimmed = line.trim();
    if (!trimmed) continue;
    const at = trimmed.indexOf("=");
    if (at === -1) env[trimmed] = "";
    else env[trimmed.slice(0, at).trim()] = trimmed.slice(at + 1);
  }
  return env;
}
const formatEnv = (env: Record<string, string> | undefined) =>
  Object.entries(env ?? {})
    .map(([key, value]) => `${key}=${value}`)
    .join("\n");

const formatCommand = (command: string[] | undefined) =>
  (command ?? []).map(quoteCommandWord).join(" ");

function optionalNumber(text: string): number | undefined {
  const value = Number(text);
  return text.trim() && Number.isFinite(value) && value > 0 ? Math.round(value) : undefined;
}

function withoutEmpty(service: StackService): StackService {
  const out: Record<string, unknown> = {};
  for (const [key, value] of Object.entries(service)) {
    if (value === undefined || value === false) continue;
    if (Array.isArray(value) && value.length === 0) continue;
    if (
      value &&
      typeof value === "object" &&
      !Array.isArray(value) &&
      Object.keys(value).length === 0
    )
      continue;
    out[key] = value;
  }
  return out as StackService;
}

/** Mounts of the stack's own files: pick a file or folder, type only the container path. */
function FileMounts({
  id,
  mounts,
  choices,
  onChange,
}: {
  id: string;
  mounts: string[];
  choices: { path: string; folder: boolean }[];
  onChange: (mounts: string[]) => void;
}) {
  const [source, setSource] = useState("");
  const [target, setTarget] = useState("");
  const [readOnly, setReadOnly] = useState(true);
  const chosen = source || choices[0]?.path || "";
  return (
    <div className="md:col-span-2">
      <Label htmlFor={`${id}-source`}>Stack files</Label>
      {mounts.length > 0 && (
        <ul className="mt-1 space-y-1">
          {mounts.map((entry) => (
            <li key={entry} className="flex items-center gap-2 font-mono text-xs">
              <span className="flex-1 truncate">{entry}</span>
              <button
                type="button"
                aria-label={`Remove mount ${entry}`}
                className="text-muted-foreground hover:text-foreground"
                onClick={() => onChange(mounts.filter((item) => item !== entry))}
              >
                ×
              </button>
            </li>
          ))}
        </ul>
      )}
      {choices.length === 0 ? (
        <p className="mt-1 text-xs text-muted-foreground">
          Add configs or html in the Files tab, then mount them here.
        </p>
      ) : (
        <div className="mt-1 flex flex-wrap items-center gap-2">
          <select
            id={`${id}-source`}
            aria-label="Stack file or folder"
            className={SELECT}
            value={chosen}
            onChange={(event) => setSource(event.target.value)}
          >
            {choices.map((choice) => (
              <option key={choice.path} value={choice.path}>
                ./{choice.path}
                {choice.folder ? "/" : ""}
              </option>
            ))}
          </select>
          <Input
            aria-label="Path in the container"
            className="max-w-xs font-mono"
            placeholder="/etc/nginx/conf.d/default.conf"
            value={target}
            onChange={(event) => setTarget(event.target.value)}
          />
          <label className="flex items-center gap-1 text-sm">
            <input
              type="checkbox"
              checked={readOnly}
              onChange={(event) => setReadOnly(event.target.checked)}
            />
            read-only
          </label>
          <Button
            type="button"
            size="sm"
            variant="secondary"
            disabled={!chosen || !target.trim().startsWith("/")}
            onClick={() => {
              onChange([...mounts, `./${chosen}:${target.trim()}${readOnly ? ":ro" : ""}`]);
              setTarget("");
            }}
          >
            Mount
          </Button>
        </div>
      )}
    </div>
  );
}

export function StackServiceForm({
  service,
  index,
  otherServices,
  imageOptions,
  fileChoices = [],
  onChange,
  onRemove,
}: {
  service: StackService;
  index: number;
  otherServices: string[];
  imageOptions: string[];
  /** Files and folders of the stack (Files tab), for the mount picker. */
  fileChoices?: { path: string; folder: boolean }[];
  onChange: (next: StackService) => void;
  onRemove: () => void;
}) {
  const id = (field: string) => `service-${index}-${field}`;
  const set = (patch: Partial<StackService>) => onChange(withoutEmpty({ ...service, ...patch }));
  const hostNetwork = service.network_mode === "host";
  const healthCommand =
    service.healthcheck && service.healthcheck.test[0] === "CMD-SHELL"
      ? service.healthcheck.test.slice(1).join(" ")
      : service.healthcheck && service.healthcheck.test[0] === "CMD"
        ? formatCommand(service.healthcheck.test.slice(1))
        : "";

  return (
    <fieldset
      className="space-y-4 rounded-lg border border-border bg-card p-4 shadow-glow"
      aria-label={`Service ${service.name || index + 1}`}
    >
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div className="grid flex-1 gap-3 md:grid-cols-2">
          <div>
            <Label htmlFor={id("name")}>Service name</Label>
            <Input
              id={id("name")}
              value={service.name}
              placeholder="camera-app"
              onChange={(event) => set({ name: event.target.value })}
            />
          </div>
          <div>
            <Label htmlFor={id("image")}>Image</Label>
            <Input
              id={id("image")}
              list={id("image-options")}
              value={service.image}
              placeholder="registry.example.com/acme/camera-app:1.4 or nginx:1.27"
              onChange={(event) => set({ image: event.target.value, image_digest: undefined })}
            />
            <datalist id={id("image-options")}>
              {imageOptions.map((option) => (
                <option key={option} value={option} />
              ))}
            </datalist>
          </div>
        </div>
        <Button type="button" variant="ghost" onClick={onRemove}>
          Remove service
        </Button>
      </div>
      <p className="text-xs text-muted-foreground">
        {hostNetwork
          ? "Uses the device's network: other services reach it at the device's address."
          : `Other services reach this as ${service.name || "its name"}${
              service.expose?.length ? ` on port ${service.expose.join(", ")}` : ""
            }.`}
      </p>

      <div className="grid gap-3 md:grid-cols-2">
        <TextField
          id={id("expose")}
          label="Internal ports"
          hint="Only other services of the stack use these. One per line, such as 1883."
          value={service.expose}
          format={joinLines}
          parse={lines}
          onChange={(expose) => set({ expose })}
          placeholder="1883"
        />
        <TextField
          id={id("ports")}
          label="Published on the device"
          hint="Reachable from outside the device. One per line, such as 8080:80."
          value={service.ports}
          format={joinLines}
          parse={lines}
          onChange={(ports) => set({ ports })}
          placeholder="8080:80"
        />
        <TextField
          id={id("environment")}
          label="Environment"
          hint="NAME=value per line. ${VAR} takes the stack's value; $$ is a literal $."
          value={service.environment}
          format={formatEnv}
          parse={parseEnv}
          onChange={(environment) => set({ environment })}
          placeholder={"MQTT_HOST=mqtt-bridge\nLOG_LEVEL=info"}
          rows={3}
        />
        <TextField
          id={id("volumes")}
          label="Volumes"
          hint="Kept across updates. name:/path or name:/path:ro per line."
          value={service.volumes}
          format={joinLines}
          parse={lines}
          onChange={(volumes) => set({ volumes })}
          placeholder="frames:/var/lib/frames"
          rows={3}
        />
        <FileMounts
          id={id("files")}
          mounts={service.files ?? []}
          choices={fileChoices}
          onChange={(files) => set({ files })}
        />
        <TextField
          id={id("command")}
          label="Command"
          hint="Leave empty for the image's own command."
          value={service.command}
          format={formatCommand}
          parse={(text) => (text.trim() ? splitCommand(text.trim()) : [])}
          onChange={(command) => set({ command })}
          rows={1}
        />
        <div className="grid grid-cols-2 gap-3">
          <div>
            <Label htmlFor={id("restart")}>Restart</Label>
            <select
              id={id("restart")}
              className={`${SELECT} mt-1 w-full`}
              value={service.restart ?? "unless-stopped"}
              onChange={(event) => set({ restart: event.target.value as RestartPolicy })}
            >
              <option value="unless-stopped">Unless stopped</option>
              <option value="always">Always</option>
              <option value="on-failure">On failure</option>
              <option value="no">Never</option>
            </select>
          </div>
          <div>
            <Label htmlFor={id("memory")}>Memory limit (MB)</Label>
            <Input
              id={id("memory")}
              inputMode="numeric"
              value={service.resources?.memory_mb ?? ""}
              onChange={(event) =>
                set({
                  resources: {
                    ...service.resources,
                    memory_mb: optionalNumber(event.target.value),
                  },
                })
              }
            />
          </div>
          <div>
            <Label htmlFor={id("cpu")}>CPU limit (cores)</Label>
            <Input
              id={id("cpu")}
              inputMode="decimal"
              value={service.resources?.cpu_millis ? service.resources.cpu_millis / 1000 : ""}
              onChange={(event) =>
                set({
                  resources: {
                    ...service.resources,
                    cpu_millis: optionalNumber(String(Number(event.target.value) * 1000)),
                  },
                })
              }
            />
          </div>
        </div>
      </div>

      {otherServices.length > 0 && (
        <div>
          <p className="text-sm font-medium">Starts after</p>
          <div className="mt-2 flex flex-wrap gap-4">
            {otherServices.map((other) => {
              const condition = service.depends_on?.[other];
              return (
                <div key={other} className="flex items-center gap-2 text-sm">
                  <label className="flex items-center gap-2">
                    <input
                      type="checkbox"
                      checked={condition !== undefined}
                      onChange={(event) => {
                        const next = { ...service.depends_on };
                        if (event.target.checked) next[other] = "service_started";
                        else delete next[other];
                        set({ depends_on: next });
                      }}
                    />
                    {other}
                  </label>
                  {condition !== undefined && (
                    <select
                      aria-label={`Wait for ${other}`}
                      className={SELECT}
                      value={condition}
                      onChange={(event) =>
                        set({
                          depends_on: {
                            ...service.depends_on,
                            [other]: event.target.value as DependsOnCondition,
                          },
                        })
                      }
                    >
                      <option value="service_started">has started</option>
                      <option value="service_healthy">is healthy</option>
                      <option value="service_completed_successfully">has finished</option>
                    </select>
                  )}
                </div>
              );
            })}
          </div>
        </div>
      )}

      <div className="grid gap-3 md:grid-cols-[2fr_1fr]">
        <div>
          <Label htmlFor={id("health")}>Health check command</Label>
          <Input
            id={id("health")}
            value={healthCommand}
            placeholder="curl -f http://localhost/health"
            onChange={(event) =>
              set({
                healthcheck: event.target.value.trim()
                  ? { ...service.healthcheck, test: ["CMD-SHELL", event.target.value] }
                  : undefined,
              })
            }
          />
        </div>
        <div>
          <Label htmlFor={id("interval")}>Check every (seconds)</Label>
          <Input
            id={id("interval")}
            inputMode="numeric"
            disabled={!service.healthcheck}
            value={service.healthcheck?.interval_seconds ?? ""}
            onChange={(event) =>
              service.healthcheck &&
              set({
                healthcheck: {
                  ...service.healthcheck,
                  interval_seconds: optionalNumber(event.target.value),
                },
              })
            }
          />
        </div>
      </div>

      <details className="rounded-md border border-border p-3">
        <summary className="cursor-pointer text-sm font-medium">Device access and networks</summary>
        <p className="mt-2 text-xs text-muted-foreground">
          Devices, host paths, the device&apos;s network and privileged mode must be allowed on the
          device types the stack is for.
        </p>
        <div className="mt-3 grid gap-3 md:grid-cols-2">
          <TextField
            id={id("devices")}
            label="Devices"
            value={service.devices}
            format={joinLines}
            parse={lines}
            onChange={(devices) => set({ devices })}
            placeholder="/dev/video0"
          />
          <TextField
            id={id("binds")}
            label="Host paths"
            hint="/path/on/device:/path/in/container[:ro]"
            value={service.binds}
            format={joinLines}
            parse={lines}
            onChange={(binds) => set({ binds })}
            placeholder="/opt/models:/models:ro"
          />
          <TextField
            id={id("networks")}
            label="Networks"
            hint="Leave empty for the stack's network, which every service shares."
            value={service.networks}
            format={joinLines}
            parse={lines}
            onChange={(networks) => set({ networks })}
            placeholder="backend"
          />
          <div className="space-y-2 pt-6 text-sm">
            <label className="flex items-center gap-2">
              <input
                type="checkbox"
                checked={hostNetwork}
                onChange={(event) =>
                  set(
                    event.target.checked
                      ? {
                          network_mode: "host",
                          ports: undefined,
                          expose: undefined,
                          networks: undefined,
                        }
                      : { network_mode: undefined },
                  )
                }
              />
              Use the device&apos;s network
            </label>
            <label className="flex items-center gap-2">
              <input
                type="checkbox"
                checked={service.privileged === true}
                onChange={(event) => set({ privileged: event.target.checked })}
              />
              Privileged
            </label>
          </div>
        </div>
      </details>
    </fieldset>
  );
}
