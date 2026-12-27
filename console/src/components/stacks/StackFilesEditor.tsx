import { useMemo, useRef, useState } from "react";
import {
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  FileArchive,
  FileCode2,
  FileText,
  Folder,
  FolderOpen,
  Lock,
  Trash2,
  Upload,
} from "lucide-react";

import { Button } from "@/components/ui/button";
import { droppedFiles, pickedFiles, type FolderFile } from "@/lib/folderUpload";
import type { BundleCheck, BundleFile } from "@/lib/stackFiles";
import { cn } from "@/lib/utils";

/** The Compose file's place in the tree: written from the Form and Compose YAML tabs. */
const COMPOSE_PATH = "compose.yaml";

function size(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

type TreeFolder = { name: string; path: string; folders: TreeFolder[]; files: BundleFile[] };

/** Files by folder, folders first, both sorted by name: "nginx/nginx.conf" sits in "nginx". */
function fileTree(files: BundleFile[]): TreeFolder {
  const root: TreeFolder = { name: "", path: "", folders: [], files: [] };
  for (const file of files) {
    const parts = file.path.split("/");
    let folder = root;
    for (let at = 0; at < parts.length - 1; at += 1) {
      const path = parts.slice(0, at + 1).join("/");
      let next = folder.folders.find((child) => child.path === path);
      if (!next) {
        next = { name: parts[at], path, folders: [], files: [] };
        folder.folders.push(next);
      }
      folder = next;
    }
    folder.files.push(file);
  }
  const sort = (folder: TreeFolder) => {
    folder.folders.sort((a, b) => a.name.localeCompare(b.name));
    folder.files.sort((a, b) => a.path.localeCompare(b.path));
    folder.folders.forEach(sort);
  };
  sort(root);
  return root;
}

function baseName(path: string): string {
  return path.slice(path.lastIndexOf("/") + 1);
}

function folderBytes(folder: TreeFolder): number {
  return (
    folder.files.reduce((sum, file) => sum + file.size_bytes, 0) +
    folder.folders.reduce((sum, child) => sum + folderBytes(child), 0)
  );
}

/**
 * The Files tab: a folder, or one .zip or .tar.gz, holds compose.yaml and every file it uses.
 * The files are shown as a tree next to compose.yaml; a click shows a file, text files can be
 * edited here. compose.yaml itself is written from the Form and Compose YAML tabs.
 */
export function StackFilesEditor({
  files,
  compose,
  check,
  importing,
  canAdd,
  onChange,
  onImport,
}: {
  files: BundleFile[];
  /** The stack's Compose file as the Form and Compose YAML tabs have it now. */
  compose: string;
  /** checkBundle of the stack: errors are ./paths compose.yaml uses that the zip lacks. */
  check: BundleCheck;
  importing: boolean;
  /** The app has a container: single files can join it. */
  canAdd: boolean;
  onChange: (files: BundleFile[]) => void;
  /** A folder's files, or one zip. */
  onImport: (files: FolderFile[] | Promise<FolderFile[]>) => void;
}) {
  const [selected, setSelected] = useState<string>(COMPOSE_PATH);
  const [closed, setClosed] = useState<Set<string>>(new Set());
  const upload = useRef<HTMLInputElement>(null);
  const folder = useRef<HTMLInputElement>(null);
  const more = useRef<HTMLInputElement>(null);
  const [over, setOver] = useState(false);
  const tree = useMemo(() => fileTree(files), [files]);
  const total = useMemo(() => files.reduce((sum, file) => sum + file.size_bytes, 0), [files]);
  // A removed file falls back to compose.yaml.
  const current = files.find((file) => file.path === selected) ?? null;
  const showingCompose = current === null;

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

  function remove(path: string) {
    onChange(files.filter((other) => other.path !== path));
    if (selected === path) setSelected(COMPOSE_PATH);
  }

  function toggle(path: string) {
    const next = new Set(closed);
    if (next.has(path)) next.delete(path);
    else next.add(path);
    setClosed(next);
  }

  function fileRow(file: BundleFile, depth: number) {
    const active = file.path === selected;
    const Icon = file.text !== null ? FileText : FileArchive;
    return (
      <li key={file.path} role="treeitem" aria-selected={active} className="group">
        <div
          className={cn(
            "flex items-center gap-1 rounded-md pr-1",
            active ? "bg-primary/15 text-foreground" : "hover:bg-muted",
          )}
          style={{ paddingLeft: `${0.5 + depth * 1}rem` }}
        >
          <button
            type="button"
            title={file.path}
            aria-label={`Open ${file.path}`}
            className="flex min-w-0 flex-1 items-center gap-2 py-1.5 text-left text-sm"
            onClick={() => setSelected(file.path)}
          >
            <Icon className="h-4 w-4 shrink-0 text-muted-foreground" />
            <span className="truncate font-mono text-xs">{baseName(file.path)}</span>
            <span className="ml-auto shrink-0 text-[11px] text-muted-foreground">
              {size(file.size_bytes)}
            </span>
          </button>
          <button
            type="button"
            aria-label={`Delete ${file.path}`}
            className="rounded p-1 text-muted-foreground opacity-60 hover:text-destructive group-hover:opacity-100"
            onClick={() => remove(file.path)}
          >
            <Trash2 className="h-3.5 w-3.5" />
          </button>
        </div>
      </li>
    );
  }

  function folderRows(folder: TreeFolder, depth: number): React.ReactNode[] {
    return [
      ...folder.folders.map((child) => {
        const open = !closed.has(child.path);
        const Chevron = open ? ChevronDown : ChevronRight;
        const FolderIcon = open ? FolderOpen : Folder;
        return (
          <li key={`dir:${child.path}`} role="treeitem" aria-expanded={open}>
            <button
              type="button"
              aria-label={`Folder ${child.path}`}
              className="flex w-full items-center gap-1.5 rounded-md py-1.5 pr-2 text-left text-sm hover:bg-muted"
              style={{ paddingLeft: `${0.25 + depth * 1}rem` }}
              onClick={() => toggle(child.path)}
            >
              <Chevron className="h-3.5 w-3.5 shrink-0 text-muted-foreground" />
              <FolderIcon className="h-4 w-4 shrink-0 text-amber-400" />
              <span className="truncate font-mono text-xs font-medium">{child.name}/</span>
              <span className="ml-auto shrink-0 text-[11px] text-muted-foreground">
                {size(folderBytes(child))}
              </span>
            </button>
            {open && <ul role="group">{folderRows(child, depth + 1)}</ul>}
          </li>
        );
      }),
      ...folder.files.map((file) => fileRow(file, depth)),
    ];
  }

  return (
    <div className="space-y-4">
      <div
        className={cn(
          "flex flex-wrap items-center gap-4 rounded-lg border bg-card p-5 shadow-glow",
          files.length ? "border-border" : "border-dashed border-primary/50",
          over && "border-primary bg-primary/10",
        )}
        aria-label="Drop the app's folder"
        onDragOver={(event) => {
          event.preventDefault();
          setOver(true);
        }}
        onDragLeave={() => setOver(false)}
        onDrop={(event) => {
          event.preventDefault();
          setOver(false);
          if (!importing) onImport(droppedFiles(event.dataTransfer));
        }}
      >
        <div className="flex h-12 w-12 shrink-0 items-center justify-center rounded-full bg-primary/15 text-primary">
          <Upload className="h-6 w-6" />
        </div>
        <div className="min-w-0 flex-1 space-y-1">
          <p className="font-semibold">
            {files.length ? "Files uploaded" : "Drop your app's folder here"}
          </p>
          <p className="text-sm text-muted-foreground">
            {files.length
              ? `compose.yaml and ${files.length} file(s), ${size(total)}. Files join them; a folder with its own compose.yaml replaces everything.`
              : "The folder with compose.yaml and the files it uses, or a .zip or .tar.gz of it. It fills the Form and Compose YAML tabs."}
          </p>
        </div>
        <Button type="button" disabled={importing} onClick={() => folder.current?.click()}>
          {importing ? "Reading…" : files.length ? "Choose another folder…" : "Choose folder…"}
        </Button>
        <Button
          type="button"
          variant="secondary"
          disabled={importing}
          onClick={() => upload.current?.click()}
        >
          Upload a zip…
        </Button>
        <input
          ref={(input) => {
            folder.current = input;
            // Not a prop React's types know.
            input?.setAttribute("webkitdirectory", "");
          }}
          type="file"
          hidden
          multiple
          aria-label="App folder"
          onChange={(event) => {
            const chosen = pickedFiles(event.target.files);
            event.target.value = "";
            if (chosen.length) onImport(chosen);
          }}
        />
        {canAdd && (
          <Button
            type="button"
            variant="secondary"
            disabled={importing}
            onClick={() => more.current?.click()}
          >
            Add files…
          </Button>
        )}
        <input
          ref={more}
          type="file"
          hidden
          multiple
          aria-label="More files"
          onChange={(event) => {
            const chosen = pickedFiles(event.target.files);
            event.target.value = "";
            if (chosen.length) onImport(chosen);
          }}
        />
        <input
          ref={upload}
          type="file"
          hidden
          accept=".zip,.tar.gz,.tgz,application/zip,application/gzip"
          aria-label="App zip"
          onChange={(event) => {
            const chosen = pickedFiles(event.target.files);
            event.target.value = "";
            if (chosen.length) onImport(chosen);
          }}
        />
      </div>

      <details className="rounded-lg border border-border bg-card px-4 py-3 text-sm text-muted-foreground">
        <summary className="cursor-pointer font-medium text-foreground">
          What goes in the folder
        </summary>
        <div className="mt-3 grid gap-4 md:grid-cols-[1fr_16rem]">
          <div className="space-y-2">
            <p>
              Put <code>compose.yaml</code> and every file it uses (configs, html, certificates the
              images do not have) in one folder. In <code>compose.yaml</code>, refer to them
              relative to it, for example{" "}
              <code>./nginx/nginx.conf:/etc/nginx/conf.d/default.conf:ro</code> or{" "}
              <code>./html:/usr/share/nginx/html:ro</code>.
            </p>
            <p>
              Uploading checks that every <code>./</code> path is in the folder. A <code>.env</code>{" "}
              is offered as variables or secrets; secrets never belong in the files.
            </p>
          </div>
          <pre className="rounded-md bg-field p-3 font-mono text-xs text-foreground">
            {
              "my-app/\n├── compose.yaml\n├── README.md   (shown on the app's page)\n├── icon.svg    (its icon)\n├── nginx/\n│   └── nginx.conf\n└── html/\n    └── index.html"
            }
          </pre>
        </div>
      </details>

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
          <p className="flex items-center gap-1.5 text-sm text-green-600">
            <CheckCircle2 className="h-4 w-4" />
            Every <code>./</code> path in compose.yaml is in the app&apos;s files.
          </p>
        )
      )}

      <div className="grid gap-4 md:grid-cols-[18rem_1fr]">
        <div className="self-start rounded-lg border border-border bg-card p-2 shadow-glow">
          <p className="px-2 pb-2 pt-1 text-xs font-semibold uppercase tracking-[0.14em] text-muted-foreground">
            Files
          </p>
          <ul role="tree" aria-label="Stack files" className="space-y-0.5">
            <li role="treeitem" aria-selected={showingCompose}>
              <button
                type="button"
                aria-label={`Open ${COMPOSE_PATH}`}
                className={cn(
                  "flex w-full items-center gap-2 rounded-md px-2 py-1.5 text-left text-sm",
                  showingCompose ? "bg-primary/15" : "hover:bg-muted",
                )}
                onClick={() => setSelected(COMPOSE_PATH)}
              >
                <FileCode2 className="h-4 w-4 shrink-0 text-primary" />
                <span className="font-mono text-xs font-medium">{COMPOSE_PATH}</span>
                <Lock className="ml-auto h-3 w-3 text-muted-foreground" aria-hidden />
              </button>
            </li>
            {folderRows(tree, 0)}
          </ul>
          {files.length === 0 && (
            <p className="px-2 pb-1 pt-2 text-xs text-muted-foreground">
              No other files. An app of images only needs none.
            </p>
          )}
        </div>

        <div className="min-w-0 rounded-lg border border-border bg-card shadow-glow">
          <div className="flex flex-wrap items-center gap-2 border-b border-border px-4 py-2.5">
            <span className="font-mono text-sm" aria-label="Open file">
              {showingCompose ? COMPOSE_PATH : current.path}
            </span>
            <span className="ml-auto text-xs text-muted-foreground">
              {showingCompose
                ? "Written from the Form and Compose YAML tabs"
                : current.text !== null
                  ? `${size(current.size_bytes)} · editable`
                  : size(current.size_bytes)}
            </span>
          </div>
          {showingCompose ? (
            <pre
              aria-label="compose.yaml"
              className="max-h-[28rem] overflow-auto p-4 font-mono text-xs leading-relaxed"
            >
              {compose}
            </pre>
          ) : current.text !== null ? (
            <textarea
              aria-label={`Content of ${current.path}`}
              spellCheck={false}
              className="h-[28rem] w-full resize-y rounded-b-lg bg-field p-4 font-mono text-xs leading-relaxed focus:outline-none"
              value={current.text}
              onChange={(event) => edit(event.target.value)}
            />
          ) : (
            <dl className="grid grid-cols-[6rem_1fr] gap-2 p-4 text-sm">
              <dt className="text-muted-foreground">Size</dt>
              <dd>{size(current.size_bytes)}</dd>
              {current.sha256 && (
                <>
                  <dt className="text-muted-foreground">SHA-256</dt>
                  <dd className="break-all font-mono text-xs">{current.sha256}</dd>
                </>
              )}
              <dd className="col-span-2 text-xs text-muted-foreground">
                Binary or large: shipped as it is. Upload the folder again to replace it.
              </dd>
            </dl>
          )}
        </div>
      </div>
    </div>
  );
}
