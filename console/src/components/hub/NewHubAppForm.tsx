import { useState, type FormEvent } from "react";

import type { HubAppDraft } from "@/api/hub";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

const ARCHITECTURES = [
  ["arm64", "arm64 (Raspberry Pi, Jetson)"],
  ["amd64", "amd64 (PC)"],
  ["armv7", "armv7 (32-bit ARM)"],
];

const lines = (text: string) =>
  text
    .split("\n")
    .map((part) => part.trim())
    .filter(Boolean);

/** "NAME=value" per line; the value may hold "=" itself. */
function variables(text: string) {
  return lines(text).map((part) => {
    const at = part.indexOf("=");
    return at < 0
      ? { name: part, value: "" }
      : { name: part.slice(0, at).trim(), value: part.slice(at + 1).trim() };
  });
}

/** The short form for a new app: MeteorCloud writes its files from it. */
export function NewHubAppForm({
  busy,
  onSubmit,
}: {
  busy: boolean;
  onSubmit: (draft: HubAppDraft) => void;
}) {
  const [page, setPage] = useState(true);
  const [login, setLogin] = useState(true);

  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const text = (name: string) => String(form.get(name) ?? "").trim();
    onSubmit({
      title: text("title"),
      summary: text("summary"),
      homepage: text("homepage"),
      license: text("license"),
      image: text("image"),
      architectures: form.getAll("architectures").map(String),
      memory_mb: Number(text("memory_mb")),
      web_port: page ? Number(text("web_port")) : null,
      device_port: page && text("device_port") ? Number(text("device_port")) : null,
      web_login: login,
      data_folders: lines(text("data_folders")),
      environment: variables(text("environment")),
    });
  };
  const field = (
    name: string,
    label: string,
    props: React.ComponentProps<typeof Input> = {},
    help?: string,
  ) => (
    <div>
      <Label htmlFor={`new-${name}`}>{label}</Label>
      <Input id={`new-${name}`} name={name} required {...props} />
      {help && <p className="mt-1 text-xs text-muted-foreground">{help}</p>}
    </div>
  );
  const area = (name: string, label: string, placeholder: string, help: string) => (
    <div>
      <Label htmlFor={`new-${name}`}>{label}</Label>
      <textarea
        id={`new-${name}`}
        name={name}
        rows={3}
        placeholder={placeholder}
        className="w-full rounded-md border border-border bg-background p-2 font-mono text-sm"
      />
      <p className="text-xs text-muted-foreground">{help}</p>
    </div>
  );

  return (
    <form
      className="grid gap-4 rounded-lg border border-border bg-card p-5 sm:grid-cols-2"
      onSubmit={submit}
    >
      {field("title", "Name", { minLength: 2, maxLength: 80, placeholder: "Shop floor page" })}
      {field(
        "image",
        "Container image",
        { placeholder: "nginx:1.29.1" },
        "With its tag. The first version number comes from it.",
      )}
      <div className="sm:col-span-2">
        {field("summary", "Summary", { minLength: 10, maxLength: 200 }, "One sentence users read.")}
      </div>
      {field("homepage", "Website", {
        type: "url",
        pattern: "https://.*",
        placeholder: "https://",
      })}
      {field(
        "license",
        "License",
        { defaultValue: "Proprietary" },
        "Of the software in the image.",
      )}
      {field("memory_mb", "Memory limit (MB)", { type: "number", min: 16, defaultValue: 256 })}
      <fieldset className="space-y-2 text-sm">
        <legend className="font-medium">The image is built for</legend>
        {ARCHITECTURES.map(([value, label]) => (
          <label key={value} className="flex items-center gap-2">
            <input
              type="checkbox"
              name="architectures"
              value={value}
              defaultChecked={value !== "armv7"}
            />
            {label}
          </label>
        ))}
      </fieldset>
      <div className="space-y-2 text-sm sm:col-span-2">
        <label className="flex items-center gap-2">
          <input type="checkbox" checked={page} onChange={(e) => setPage(e.target.checked)} />
          It has a web page
        </label>
        {page && (
          <label className="flex items-center gap-2">
            <input type="checkbox" checked={login} onChange={(e) => setLogin(e.target.checked)} />
            The page asks for a login (otherwise it gets a web address only when someone asks for
            one)
          </label>
        )}
      </div>
      {page &&
        field("web_port", "Port in the container", {
          type: "number",
          min: 1,
          max: 65535,
          placeholder: "80",
        })}
      {page &&
        field(
          "device_port",
          "Port on the device",
          { type: "number", min: 1, max: 65535, required: false },
          "Empty: the same port. No other app on the device may use it.",
        )}
      {area(
        "data_folders",
        "Folders to keep",
        "/data",
        "In the container, one per line. Their data stays through updates.",
      )}
      {area(
        "environment",
        "Settings",
        "TZ=UTC",
        "Environment variables, one NAME=value per line. No passwords here.",
      )}
      <div className="sm:col-span-2">
        <Button type="submit" disabled={busy}>
          {busy ? "Preparing..." : "Continue"}
        </Button>
        <p className="mt-2 text-xs text-muted-foreground">
          Nothing is published yet: next you see the app&apos;s files and can change them.
        </p>
      </div>
    </form>
  );
}
