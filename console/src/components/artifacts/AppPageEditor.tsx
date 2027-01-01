import { useState } from "react";

import {
  saveAppPage,
  type AppPage,
  type AppSetting,
  type AppSettingType,
  type Artifact,
} from "@/api/fleet";
import { ApiError } from "@/api/http";
import { Markdown } from "@/components/assistant/Markdown";
import { HubIcon } from "@/components/hub/HubIcon";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { iconAddress, unlabelledVariables } from "@/components/workloads/appSettings";

const TYPES: { value: AppSettingType; label: string }[] = [
  { value: "text", label: "Text" },
  { value: "number", label: "Number" },
  { value: "switch", label: "On / off" },
  { value: "choice", label: "Choice" },
  { value: "password", label: "Password" },
];
const selectClass = "h-10 w-full rounded-md border border-border bg-background px-3 text-sm";

/** "value" or "value = Label", one per line; a value may have "=" itself (--log=debug). */
function optionText(option: AppSetting["options"][number]): string {
  return option.label ? `${option.value} = ${option.label}` : option.value;
}

function optionsText(options: AppSetting["options"]): string {
  return options.map(optionText).join("\n");
}

/**
 * The options as typed; a line that did not change stays the option it was ("a = b" can be a value).
 * Two options can read the same: each one stands for one line, in order.
 */
function readOptions(text: string, before: AppSetting["options"]): AppSetting["options"] {
  // Also an option with nothing in it, which has an empty line.
  if (text === optionsText(before)) return before;
  const left = [...before];
  return text
    .split("\n")
    .map((line) => line.trim())
    .filter(Boolean)
    .map((line) => {
      const same = left.findIndex((option) => optionText(option).trim() === line);
      if (same >= 0) return left.splice(same, 1)[0];
      const at = line.indexOf(" = ");
      return at < 0
        ? { value: line, label: "" }
        : { value: line.slice(0, at).trim(), label: line.slice(at + 3).trim() };
    });
}

/** A setting while it is edited: its options as typed. */
type Draft = AppSetting & { optionsText: string };

function toDraft(setting: AppSetting): Draft {
  return { ...setting, optionsText: optionsText(setting.options) };
}

function fromDraft({ optionsText: text, ...setting }: Draft): AppSetting {
  const noDefault = setting.type === "password" || !setting.default;
  return {
    ...setting,
    name: setting.name.trim(),
    label: setting.label.trim() || setting.name.trim(),
    default: noDefault ? null : setting.default,
    options: setting.type === "choice" ? readOptions(text, setting.options) : [],
  };
}

function SettingRow({
  draft,
  index,
  onChange,
  onRemove,
}: {
  draft: Draft;
  index: number;
  onChange: (change: Partial<Draft>) => void;
  onRemove: () => void;
}) {
  const id = (field: string) => `app-setting-${index}-${field}`;
  return (
    <fieldset className="space-y-3 rounded-md border border-border p-3">
      <legend className="sr-only">Setting {index + 1}</legend>
      <div className="grid gap-3 sm:grid-cols-3">
        <div>
          <Label htmlFor={id("label")}>Question</Label>
          <Input
            id={id("label")}
            placeholder="Time zone"
            value={draft.label}
            onChange={(event) => onChange({ label: event.target.value })}
          />
        </div>
        <div>
          <Label htmlFor={id("name")}>Variable</Label>
          <Input
            id={id("name")}
            className="font-mono"
            placeholder="TZ"
            value={draft.name}
            onChange={(event) => onChange({ name: event.target.value })}
          />
        </div>
        <div>
          <Label htmlFor={id("type")}>Answer</Label>
          <select
            id={id("type")}
            className={selectClass}
            value={draft.type}
            onChange={(event) =>
              onChange({
                type: event.target.value as AppSettingType,
                default: event.target.value === "switch" ? "false" : null,
              })
            }
          >
            {TYPES.map((type) => (
              <option key={type.value} value={type.value}>
                {type.label}
              </option>
            ))}
          </select>
        </div>
      </div>
      {draft.type === "choice" && (
        <div>
          <Label htmlFor={id("options")}>Options</Label>
          <textarea
            id={id("options")}
            className="min-h-20 w-full rounded-md border border-border bg-background px-3 py-2 text-sm"
            placeholder={"info = Normal\ndebug = Everything"}
            value={draft.optionsText}
            onChange={(event) => onChange({ optionsText: event.target.value })}
          />
          <p className="text-xs text-muted-foreground">One per line: value, or value = label.</p>
        </div>
      )}
      <div className="grid gap-3 sm:grid-cols-3">
        <div className="sm:col-span-2">
          <Label htmlFor={id("help")}>Help</Label>
          <Input
            id={id("help")}
            value={draft.help}
            onChange={(event) => onChange({ help: event.target.value })}
          />
        </div>
        {draft.type === "switch" ? (
          <label className="flex items-center gap-2 self-end pb-2 text-sm">
            <input
              type="checkbox"
              checked={draft.default === "true"}
              onChange={(event) => onChange({ default: event.target.checked ? "true" : "false" })}
            />
            On by default
          </label>
        ) : (
          draft.type !== "password" && (
            <div>
              <Label htmlFor={id("default")}>Default</Label>
              <Input
                id={id("default")}
                value={draft.default ?? ""}
                onChange={(event) => onChange({ default: event.target.value })}
              />
            </div>
          )
        )}
      </div>
      <div className="flex items-center justify-between">
        <label className="flex items-center gap-2 text-sm">
          <input
            type="checkbox"
            checked={draft.required}
            onChange={(event) => onChange({ required: event.target.checked })}
          />
          Required
        </label>
        <Button
          type="button"
          variant="ghost"
          size="sm"
          aria-label={`Remove ${draft.label || draft.name || `setting ${index + 1}`}`}
          onClick={onRemove}
        >
          Remove
        </Button>
      </div>
    </fieldset>
  );
}

/** Edits the README, icon, summary, web page and settings of a version. No new version is made. */
export function AppPageEditor({
  token,
  organizationId,
  artifact,
  page,
  onClose,
  onSaved,
}: {
  token: string;
  organizationId: string;
  artifact: Artifact;
  page: AppPage;
  onClose: () => void;
  onSaved: (page: AppPage) => void;
}) {
  const [summary, setSummary] = useState(page.summary);
  const [readme, setReadme] = useState(page.readme);
  const [icon, setIcon] = useState(page.icon);
  const [port, setPort] = useState(page.web ? String(page.web.port) : "");
  const [service, setService] = useState(page.web?.service ?? "");
  const [drafts, setDrafts] = useState<Draft[]>(() => page.settings.map(toDraft));
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // A systemd service takes its settings from its unit file.
  const hasSettings = artifact.kind === "docker" || artifact.kind === "docker_compose";
  const services = Array.isArray(artifact.spec?.services)
    ? (artifact.spec.services as { name: string }[]).map((item) => item.name)
    : [];
  const spec = artifact.spec ?? null;
  const missing = unlabelledVariables(spec, drafts);

  function addSetting(name: string) {
    const secret = Array.isArray(spec?.secret_env) && spec.secret_env.includes(name);
    const setting: AppSetting = {
      name,
      label: "",
      type: secret ? "password" : "text",
      help: "",
      required: secret,
      default: null,
      options: [],
    };
    setDrafts([...drafts, toDraft(setting)]);
  }

  async function onIcon(file: File | undefined) {
    if (file) setIcon(await file.text());
  }

  async function onSave() {
    setError(null);
    setSaving(true);
    try {
      const web = port.trim()
        ? { port: Number(port), service: services.length > 1 && service ? service : null }
        : null;
      const next = { summary, readme, icon, web, settings: drafts.map(fromDraft) };
      onSaved(await saveAppPage(token, organizationId, artifact.id, next));
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not save. Try again.");
      setSaving(false);
    }
  }

  return (
    <form
      aria-label="Edit README and settings"
      className="space-y-5 rounded-lg border border-border bg-card p-5 shadow-glow"
      onSubmit={(event) => {
        event.preventDefault();
        void onSave();
      }}
    >
      <p className="text-sm text-muted-foreground">
        For version {artifact.version}, without making a new one. The next version starts with the
        same texts.
      </p>
      <div>
        <Label htmlFor="app-summary">Summary</Label>
        <Input
          id="app-summary"
          maxLength={200}
          placeholder="What the app does, in one line"
          value={summary}
          onChange={(event) => setSummary(event.target.value)}
        />
      </div>
      <div className="flex items-end gap-3">
        {icon && <HubIcon src={iconAddress(icon)} className="h-14 w-14" />}
        <div>
          <Label htmlFor="app-icon">Icon (SVG)</Label>
          <Input
            id="app-icon"
            type="file"
            accept=".svg,image/svg+xml"
            onChange={(event) => void onIcon(event.target.files?.[0])}
          />
        </div>
        {icon && (
          <Button type="button" variant="ghost" onClick={() => setIcon(null)}>
            Remove icon
          </Button>
        )}
      </div>
      <div>
        <Label htmlFor="app-readme">README</Label>
        <textarea
          id="app-readme"
          className="min-h-48 w-full rounded-md border border-border bg-background px-3 py-2 font-mono text-sm"
          placeholder={"What it does, what it needs, how to use it.\n\n- Markdown works here"}
          value={readme}
          onChange={(event) => setReadme(event.target.value)}
        />
        {readme.trim() && (
          <details className="mt-2">
            <summary className="cursor-pointer text-sm">Preview</summary>
            <Markdown text={readme} />
          </details>
        )}
      </div>
      {hasSettings && (
        <>
          <div className="grid gap-3 sm:grid-cols-2">
            <div>
              <Label htmlFor="app-web-port">Web page port</Label>
              <Input
                id="app-web-port"
                inputMode="numeric"
                placeholder="None"
                value={port}
                onChange={(event) => setPort(event.target.value.trim())}
              />
              <p className="text-xs text-muted-foreground">The port inside the container.</p>
            </div>
            {services.length > 1 && (
              <div>
                <Label htmlFor="app-web-service">Service with the web page</Label>
                <select
                  id="app-web-service"
                  className={selectClass}
                  value={service}
                  onChange={(event) => setService(event.target.value)}
                >
                  <option value="">Choose…</option>
                  {services.map((name) => (
                    <option key={name} value={name}>
                      {name}
                    </option>
                  ))}
                </select>
              </div>
            )}
          </div>
          <div className="space-y-3">
            <div>
              <h3 className="text-sm font-medium">Settings</h3>
              <p className="text-xs text-muted-foreground">
                What a Deploy asks for. Each answer becomes the value of a variable the app reads.
              </p>
            </div>
            {drafts.map((draft, index) => (
              <SettingRow
                key={index}
                draft={draft}
                index={index}
                onChange={(change) =>
                  setDrafts(
                    drafts.map((item, at) => (at === index ? { ...item, ...change } : item)),
                  )
                }
                onRemove={() => setDrafts(drafts.filter((_, at) => at !== index))}
              />
            ))}
            <div className="flex flex-wrap items-center gap-2">
              <Button type="button" variant="secondary" size="sm" onClick={() => addSetting("")}>
                Add setting
              </Button>
              {missing.slice(0, 20).map((name) => (
                <Button
                  key={name}
                  type="button"
                  variant="outline"
                  size="sm"
                  className="font-mono"
                  aria-label={`Add setting for ${name}`}
                  onClick={() => addSetting(name)}
                >
                  + {name}
                </Button>
              ))}
            </div>
          </div>
        </>
      )}
      {error && (
        <p role="alert" className="rounded-md bg-ember px-2 py-1 text-sm font-medium text-midnight">
          {error}
        </p>
      )}
      <div className="flex gap-2">
        <Button type="submit" disabled={saving}>
          {saving ? "Saving…" : "Save"}
        </Button>
        <Button type="button" variant="ghost" onClick={onClose}>
          Cancel
        </Button>
      </div>
    </form>
  );
}
