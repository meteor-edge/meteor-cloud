import { useRef, useState } from "react";

import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import type { BundleCheck, BundleFile } from "@/lib/stackFiles";

function size(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

/**
 * The Stack files tab: the files a stack ships next to compose.yaml, from one uploaded zip.
 * Everything is placed and referenced in the zip itself (./path, relative to compose.yaml);
 * this tab shows what came in, whether every ./path is there, and edits text files.
 */
export function StackFilesEditor({
  files,
  check,
  importing,
  onChange,
  onImport,
}: {
  files: BundleFile[];
  /** checkBundle of the stack: errors are ./paths compose.yaml uses that the zip lacks. */
  check: BundleCheck;
  importing: boolean;
  onChange: (files: BundleFile[]) => void;
  onImport: (archive: File | undefined) => void;
}) {
  const [selected, setSelected] = useState<string | null>(files[0]?.path ?? null);
  const upload = useRef<HTMLInputElement>(null);
  // The first file until one is picked (files may arrive after the tab opens).
  const current = files.find((file) => file.path === (selected ?? files[0]?.path)) ?? null;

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

  return (
    <div className="space-y-4">
      <div className="space-y-2 rounded-md border border-border bg-card p-3 text-sm text-muted-foreground">
        <p>
          Put <code>compose.yaml</code> and every file it uses (configs, html, certificates the
          images do not have) in one <strong>.zip</strong> or <strong>.tar.gz</strong>. In{" "}
          <code>compose.yaml</code>, refer to them relative to it, for example{" "}
          <code>./nginx/nginx.conf:/etc/nginx/conf.d/default.conf:ro</code> or{" "}
          <code>./html:/usr/share/nginx/html:ro</code>.
        </p>
        <pre className="rounded-md bg-field p-2 font-mono text-xs text-foreground">
          {"my-stack.zip\n├── compose.yaml\n├── nginx/nginx.conf\n└── html/index.html"}
        </pre>
        <p>
          Uploading fills the Form and Compose YAML, lists the files here and checks that every{" "}
          <code>./</code> path is in the zip. A <code>.env</code> is offered as variables or
          secrets; secrets never belong in the files.
        </p>
      </div>

      <div className="flex flex-wrap items-center gap-2">
        <Button type="button" disabled={importing} onClick={() => upload.current?.click()}>
          {importing ? "Reading…" : files.length ? "Upload another zip…" : "Upload stack zip…"}
        </Button>
        <input
          ref={upload}
          type="file"
          hidden
          accept=".zip,.tar.gz,.tgz,application/zip,application/gzip"
          aria-label="Stack zip"
          onChange={(event) => {
            onImport(event.target.files?.[0]);
            event.target.value = "";
          }}
        />
        {files.length > 0 && (
          <span className="text-xs text-muted-foreground">
            Another zip replaces the services and all files.
          </span>
        )}
      </div>

      {check.errors.length > 0 ? (
        <ul
          role="alert"
          aria-label="Stack files problems"
          className="space-y-1 rounded-md bg-ember px-3 py-2 text-sm font-medium text-midnight"
        >
          {check.errors.map((message) => (
            <li key={message}>{message}</li>
          ))}
        </ul>
      ) : (
        files.length > 0 && (
          <p className="text-sm text-green-600">
            ✓ Every <code>./</code> path in compose.yaml is in the stack&apos;s files.
          </p>
        )
      )}

      {files.length === 0 ? (
        <p className="text-sm text-muted-foreground">
          This stack ships no files. Stacks of images only need none.
        </p>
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

          {current &&
            (current.text !== null ? (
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
              <dl className="grid grid-cols-[6rem_1fr] gap-1 self-start rounded-md border border-border p-3 text-sm">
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
                  Binary or large: shipped as it is. Upload the zip again to replace it.
                </dd>
              </dl>
            ))}
        </div>
      )}
    </div>
  );
}
