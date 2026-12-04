import { useRef, useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import type { StackService } from "@/lib/stackCompose";
import { bundlePathProblem, readLocalFile, type BundleFile } from "@/lib/stackFiles";

const SELECT = "h-10 rounded-md border border-input bg-field px-3 text-sm text-foreground";

function size(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

/**
 * The Stack files tab: files the stack ships next to compose.yaml. Text files are edited here;
 * binary files show their size and hash. "Mount into service" adds the ./path volume line.
 */
export function StackFilesEditor({
  files,
  services,
  onChange,
  onMount,
}: {
  files: BundleFile[];
  services: StackService[];
  onChange: (files: BundleFile[]) => void;
  onMount: (service: string, entry: string) => void;
}) {
  const [selected, setSelected] = useState<string | null>(files[0]?.path ?? null);
  const [newPath, setNewPath] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [mountService, setMountService] = useState("");
  const [mountTarget, setMountTarget] = useState("");
  const upload = useRef<HTMLInputElement>(null);
  const current = files.find((file) => file.path === selected) ?? null;

  /** Add files at once (several uploads), or none when one of them cannot be added. */
  function add(...added: BundleFile[]) {
    const paths = new Set(files.map((file) => file.path));
    for (const file of added) {
      const problem = bundlePathProblem(file.path);
      if (problem) {
        setError(`${file.path}: ${problem}`);
        return false;
      }
      if (paths.has(file.path)) {
        setError(`${file.path} is already a file of the stack.`);
        return false;
      }
      paths.add(file.path);
    }
    setError(null);
    onChange([...files, ...added].sort((a, b) => (a.path < b.path ? -1 : 1)));
    setSelected(added[added.length - 1]?.path ?? null);
    return true;
  }

  function edit(text: string) {
    if (!current) return;
    onChange(
      files.map((file) =>
        file.path === current.path
          ? { ...file, text, keep: false, size_bytes: new TextEncoder().encode(text).length }
          : file,
      ),
    );
  }

  async function onUpload(list: FileList | null) {
    const folder = newPath.trim().replace(/\/+$/, "");
    const read = await Promise.all(
      Array.from(list ?? []).map((picked) =>
        readLocalFile(picked, folder ? `${folder}/${picked.name}` : picked.name),
      ),
    );
    if (read.length) add(...read);
    if (upload.current) upload.current.value = "";
  }

  const serviceNames = services.map((service) => service.name).filter(Boolean);
  const chosenService = mountService || serviceNames[0] || "";

  return (
    <div className="space-y-4">
      <p className="rounded-md border border-border bg-card p-3 text-sm text-muted-foreground">
        Files the stack ships next to its Compose file: configs, html, certificates the images do
        not have. Services mount them with a path that starts with <code>./</code>. For example add{" "}
        <code>nginx/nginx.conf</code> here and mount{" "}
        <code>./nginx/nginx.conf:/etc/nginx/conf.d/default.conf:ro</code> into an nginx service, or
        a folder such as <code>./html:/usr/share/nginx/html:ro</code>. Secrets belong in stack
        secrets, not in files.
      </p>

      <div className="flex flex-wrap items-end gap-2">
        <div className="min-w-64 flex-1">
          <Label htmlFor="stack-new-file">Path in the stack</Label>
          <Input
            id="stack-new-file"
            className="font-mono"
            value={newPath}
            placeholder="nginx/nginx.conf"
            onChange={(event) => setNewPath(event.target.value)}
          />
        </div>
        <Button
          type="button"
          variant="secondary"
          disabled={!newPath.trim()}
          onClick={() => {
            if (add({ path: newPath.trim(), size_bytes: 0, text: "" })) setNewPath("");
          }}
        >
          New text file
        </Button>
        <Button type="button" variant="secondary" onClick={() => upload.current?.click()}>
          Upload files…
        </Button>
        <input
          ref={upload}
          type="file"
          multiple
          hidden
          aria-label="Upload stack files"
          onChange={(event) => void onUpload(event.target.files)}
        />
      </div>
      <p className="text-xs text-muted-foreground">
        Uploads go into the folder typed above (or the stack root when it is empty).
      </p>
      {error && (
        <p role="alert" className="rounded-md bg-ember px-2 py-1 text-sm font-medium text-midnight">
          {error}
        </p>
      )}

      {files.length === 0 ? (
        <p className="text-sm text-muted-foreground">This stack ships no files.</p>
      ) : (
        <div className="grid gap-4 md:grid-cols-[16rem_1fr]">
          <ul aria-label="Stack files" className="space-y-1">
            {files.map((file) => (
              <li key={file.path} className="flex items-center gap-1">
                <button
                  type="button"
                  className={`flex-1 truncate rounded-md px-2 py-1 text-left font-mono text-xs ${
                    file.path === selected ? "bg-muted" : "hover:bg-muted"
                  }`}
                  onClick={() => setSelected(file.path)}
                >
                  {file.path}
                </button>
                <button
                  type="button"
                  aria-label={`Delete ${file.path}`}
                  className="px-1 text-muted-foreground hover:text-foreground"
                  onClick={() => {
                    onChange(files.filter((other) => other.path !== file.path));
                    if (selected === file.path) setSelected(null);
                  }}
                >
                  ×
                </button>
              </li>
            ))}
          </ul>

          {current && (
            <div className="space-y-3">
              {current.text !== null ? (
                <div>
                  <Label htmlFor="stack-file-text">{current.path}</Label>
                  <textarea
                    id="stack-file-text"
                    spellCheck={false}
                    className="h-80 w-full rounded-md border border-input bg-field p-3 font-mono text-sm"
                    value={current.text}
                    onChange={(event) => edit(event.target.value)}
                  />
                </div>
              ) : (
                <dl className="grid grid-cols-[6rem_1fr] gap-1 rounded-md border border-border p-3 text-sm">
                  <dt className="text-muted-foreground">File</dt>
                  <dd className="font-mono">{current.path}</dd>
                  <dt className="text-muted-foreground">Size</dt>
                  <dd>{size(current.size_bytes)}</dd>
                  {current.sha256 && (
                    <>
                      <dt className="text-muted-foreground">SHA-256</dt>
                      <dd className="break-all font-mono text-xs">{current.sha256}</dd>
                    </>
                  )}
                  <dd className="col-span-2 text-xs text-muted-foreground">
                    Binary or large: shipped as it is. Upload it again to replace it.
                  </dd>
                </dl>
              )}

              {serviceNames.length > 0 && (
                <form
                  aria-label="Mount into service"
                  className="flex flex-wrap items-end gap-2"
                  onSubmit={(event) => {
                    event.preventDefault();
                    const target = mountTarget.trim();
                    if (!target.startsWith("/")) return;
                    onMount(chosenService, `./${current.path}:${target}:ro`);
                    setMountTarget("");
                  }}
                >
                  <div>
                    <Label htmlFor="stack-mount-service">Mount into service</Label>
                    <select
                      id="stack-mount-service"
                      className={`${SELECT} block`}
                      value={chosenService}
                      onChange={(event) => setMountService(event.target.value)}
                    >
                      {serviceNames.map((name) => (
                        <option key={name} value={name}>
                          {name}
                        </option>
                      ))}
                    </select>
                  </div>
                  <div className="min-w-64 flex-1">
                    <Label htmlFor="stack-mount-target">Path in the container</Label>
                    <Input
                      id="stack-mount-target"
                      className="font-mono"
                      value={mountTarget}
                      placeholder="/etc/nginx/conf.d/default.conf"
                      onChange={(event) => setMountTarget(event.target.value)}
                    />
                  </div>
                  <Button
                    type="submit"
                    variant="secondary"
                    disabled={!mountTarget.trim().startsWith("/")}
                  >
                    Mount read-only
                  </Button>
                </form>
              )}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
