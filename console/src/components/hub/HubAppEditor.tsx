import { useState } from "react";

import type { HubAppFile } from "@/api/hub";
import {
  fileText,
  manifestImages,
  manifestValue,
  setManifestImage,
  setManifestValue,
  sortedPaths,
  withFile,
  type ManifestKey,
} from "@/components/hub/appFiles";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

const FIELDS: { key: ManifestKey; label: string; help?: string }[] = [
  { key: "title", label: "Name" },
  { key: "summary", label: "Summary" },
  {
    key: "version",
    label: "Version",
    help: "Must be higher than the current one, so users get the update.",
  },
];

/** What users change most as fields, and every file of the app below. */
export function HubAppEditor({
  files,
  onChange,
}: {
  files: HubAppFile[];
  onChange: (files: HubAppFile[]) => void;
}) {
  const [open, setOpen] = useState("app.toml");
  const [adding, setAdding] = useState("");
  const toml = fileText(files, "app.toml");
  const setToml = (text: string) => onChange(withFile(files, "app.toml", text));
  const current = files.find((file) => file.path === open);
  const newPath = adding.trim();

  return (
    <div className="space-y-6">
      <div className="grid gap-4 rounded-lg border border-border bg-card p-5 sm:grid-cols-2">
        {FIELDS.map(({ key, label, help }) => {
          const value = manifestValue(toml, key);
          return (
            <div key={key} className={key === "summary" ? "sm:col-span-2" : undefined}>
              <Label htmlFor={`app-${key}`}>{label}</Label>
              <Input
                id={`app-${key}`}
                value={value ?? ""}
                disabled={value === null}
                placeholder={value === null ? "Change it in app.toml below" : undefined}
                onChange={(event) => setToml(setManifestValue(toml, key, event.target.value))}
              />
              {help && <p className="mt-1 text-xs text-muted-foreground">{help}</p>}
            </div>
          );
        })}
        {manifestImages(toml).map((image, index) => (
          <div key={index}>
            <Label htmlFor={`app-image-${index}`}>
              {index === 0 ? "Container image" : `Container image ${index + 1}`}
            </Label>
            <Input
              id={`app-image-${index}`}
              value={image}
              onChange={(event) => setToml(setManifestImage(toml, index, event.target.value))}
            />
            <p className="mt-1 text-xs text-muted-foreground">
              Change the tag for a newer release. MeteorCloud looks up its digest when you publish.
            </p>
          </div>
        ))}
      </div>

      <div className="grid gap-4 md:grid-cols-[14rem_1fr]">
        <div className="space-y-3">
          <h2 className="text-sm font-medium">Files</h2>
          <ul className="space-y-1 text-sm">
            {sortedPaths(files).map((path) => (
              <li key={path}>
                <button
                  type="button"
                  aria-current={path === open}
                  className={`w-full break-all rounded-md px-2 py-1 text-left ${
                    path === open ? "bg-muted font-medium" : "hover:bg-muted"
                  }`}
                  onClick={() => setOpen(path)}
                >
                  {path}
                </button>
              </li>
            ))}
          </ul>
          <form
            className="flex gap-1"
            onSubmit={(event) => {
              event.preventDefault();
              if (!newPath || files.some((file) => file.path === newPath)) return;
              onChange([...files, { path: newPath, text: "" }]);
              setOpen(newPath);
              setAdding("");
            }}
          >
            <Input
              aria-label="New file"
              placeholder="files/config.yaml"
              value={adding}
              onChange={(event) => setAdding(event.target.value)}
            />
            <Button type="submit" size="sm" variant="secondary" disabled={!newPath}>
              Add
            </Button>
          </form>
        </div>
        <div className="space-y-2">
          <div className="flex items-center justify-between gap-2">
            <p className="font-mono text-sm">{open}</p>
            {open !== "app.toml" && current && (
              <Button
                type="button"
                size="sm"
                variant="ghost"
                onClick={() => {
                  onChange(files.filter((file) => file.path !== open));
                  setOpen("app.toml");
                }}
              >
                Delete file
              </Button>
            )}
          </div>
          {current && current.text == null ? (
            <p className="text-sm text-muted-foreground">
              Not a text file. It is published as it is; to change it, download the app, replace the
              file and upload the zip.
            </p>
          ) : (
            <textarea
              aria-label={`Content of ${open}`}
              className="h-[32rem] w-full rounded-md border border-border bg-background p-3 font-mono text-xs"
              spellCheck={false}
              value={current?.text ?? ""}
              onChange={(event) => onChange(withFile(files, open, event.target.value))}
            />
          )}
        </div>
      </div>
    </div>
  );
}
