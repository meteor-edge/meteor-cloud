import {
  AlertTriangle,
  CheckCircle2,
  Cog,
  Download,
  FileCode2,
  FileText,
  Folder,
  XCircle,
} from "lucide-react";

import type { SystemdInspection, SystemdUnitLine } from "@/api/fleet";
import { Button } from "@/components/ui/button";
import { exampleAppName, systemdExample, type SystemdExampleKind } from "@/lib/systemdExamples";
import { cn, formatBytes } from "@/lib/utils";
import { buildZip } from "@/lib/zipWriter";

function download(kind: SystemdExampleKind, app: string) {
  const bytes = buildZip(systemdExample(kind, app));
  const url = URL.createObjectURL(new Blob([bytes as BlobPart], { type: "application/zip" }));
  const link = document.createElement("a");
  link.href = url;
  link.download = `${app}.zip`;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

/**
 * How to lay out a systemd bundle: example zips to download, and (folded) a tree of one with the
 * unit naming its files relative to the zip. The control plane writes the device paths at upload.
 */
export function SystemdLayoutGuide({ name }: { name: string }) {
  const app = exampleAppName(name);
  const rows: [string, string][] = [
    [`${app}.zip`, ""],
    [`├── ${app}.service`, "ExecStart=bin/run.sh"],
    ["├── bin/", ""],
    ["│   └── run.sh", "a script or a binary"],
    ["└── app/", "other files (code, config)"],
  ];
  return (
    <div
      className="mt-2 rounded-md border border-border bg-muted/40 p-3 text-xs"
      aria-label="How to lay out a systemd zip"
    >
      <p>
        A <code>.service</code> file, or a <code>.zip</code> / <code>.tar.gz</code> with the unit
        and the files it runs. Start from an example:
      </p>
      <div className="mt-2 flex flex-wrap gap-2">
        <Button type="button" variant="outline" size="sm" onClick={() => download("bash", app)}>
          <Download className="mr-1.5 h-3.5 w-3.5" aria-hidden />
          Bash example
        </Button>
        <Button type="button" variant="outline" size="sm" onClick={() => download("python", app)}>
          <Download className="mr-1.5 h-3.5 w-3.5" aria-hidden />
          Python example
        </Button>
      </div>
      <details className="mt-2">
        <summary className="cursor-pointer font-medium">How to build the zip</summary>
        <div className="mt-2 font-mono leading-5">
          {rows.map(([path, note]) => (
            <div key={path} className="grid grid-cols-[minmax(0,11rem)_1fr] gap-x-3">
              <span className="truncate whitespace-pre">{path}</span>
              {note && <span className="text-muted-foreground"># {note}</span>}
            </div>
          ))}
        </div>
        <ul className="mt-2 list-disc space-y-1 pl-4 text-muted-foreground">
          <li>
            In the unit, name files relative to the zip: <code>ExecStart=bin/run.sh</code>, or{" "}
            <code>ExecStart=/usr/bin/python3 app/main.py</code>. The device gets them in{" "}
            <code>/opt/meteor/apps/{app}/current/</code> and the paths are written for you.
          </li>
          <li>
            Logs: just print (<code>echo</code>, <code>print</code>); the device&apos;s Logs tab
            shows it. State that must survive updates goes in <code>$METEOR_DATA_DIR</code> (
            <code>/var/lib/{app}</code>), set for you; the app&apos;s own folder is replaced each
            version.
          </li>
          <li>
            A compiled program must be built for the device&apos;s CPU; Python packages go in the
            zip (<code>pip install --target lib</code>).
          </li>
          <li>You review the files and the unit before anything is uploaded.</li>
        </ul>
      </details>
    </div>
  );
}

type TreeNode = { name: string; folders: Map<string, TreeNode>; files: TreeFile[] };
type TreeFile = {
  name: string;
  path: string;
  size: number | null;
  executable: boolean;
  unit: boolean;
};

function buildTree(found: SystemdInspection): TreeNode {
  const root: TreeNode = { name: "", folders: new Map(), files: [] };
  const add = (path: string, file: Omit<TreeFile, "name" | "path">) => {
    const parts = path.split("/");
    let node = root;
    for (const part of parts.slice(0, -1)) {
      let next = node.folders.get(part);
      if (!next) {
        next = { name: part, folders: new Map(), files: [] };
        node.folders.set(part, next);
      }
      node = next;
    }
    node.files.push({ name: parts[parts.length - 1], path, ...file });
  };
  if (found.unit_path) {
    add(found.unit_path, { size: found.unit?.length ?? null, executable: false, unit: true });
  }
  for (const file of found.files) {
    add(file.path, { size: file.size_bytes, executable: file.executable, unit: false });
  }
  return root;
}

function treeRows(node: TreeNode, depth: number): React.ReactNode[] {
  const folders = [...node.folders.values()].sort((a, b) => a.name.localeCompare(b.name));
  const files = [...node.files].sort((a, b) => a.name.localeCompare(b.name));
  const pad = { paddingLeft: `${depth * 1}rem` };
  return [
    ...folders.flatMap((folder) => [
      <li
        key={`dir:${depth}:${folder.name}`}
        role="treeitem"
        className="flex items-center gap-1.5 py-0.5"
        style={pad}
      >
        <Folder className="h-4 w-4 shrink-0 text-amber-400" aria-hidden />
        <span className="font-mono text-xs font-medium">{folder.name}/</span>
      </li>,
      ...treeRows(folder, depth + 1),
    ]),
    ...files.map((file) => {
      const Icon = file.unit ? Cog : file.executable ? FileCode2 : FileText;
      return (
        <li
          key={file.path}
          role="treeitem"
          className="flex items-center gap-1.5 py-0.5"
          style={pad}
        >
          <Icon
            className={cn("h-4 w-4 shrink-0", file.unit ? "text-primary" : "text-muted-foreground")}
            aria-hidden
          />
          <span className="truncate font-mono text-xs">{file.name}</span>
          {file.unit && (
            <span className="rounded bg-primary/15 px-1.5 text-[10px] font-medium text-primary">
              unit
            </span>
          )}
          {file.executable && (
            <span className="rounded bg-muted px-1.5 text-[10px] font-medium">executable</span>
          )}
          {file.size !== null && (
            <span className="ml-auto shrink-0 pl-2 text-[11px] text-muted-foreground">
              {formatBytes(file.size)}
            </span>
          )}
        </li>
      );
    }),
  ];
}

function UnitLines({ lines }: { lines: SystemdUnitLine[] }) {
  return (
    <pre className="max-h-72 overflow-y-auto rounded-md border border-border bg-muted/40 py-2 font-mono text-xs leading-5">
      {lines.flatMap((line, index) => {
        const rows = [];
        if (line.change === "rewritten" && line.was !== null) {
          rows.push(
            <div
              key={`${index}-was`}
              className="flex bg-ember/15 px-2 text-muted-foreground line-through"
              title="As uploaded"
            >
              <span className="w-4 shrink-0 select-none no-underline">-</span>
              <span className="min-w-0 whitespace-pre-wrap break-all">{line.was}</span>
            </div>,
          );
        }
        rows.push(
          <div
            key={index}
            className={cn("flex px-2", line.change && "bg-emerald-500/15")}
            title={
              line.change === "added"
                ? "Added by MeteorCloud"
                : line.change === "rewritten"
                  ? "Path written for the device"
                  : undefined
            }
          >
            <span className="w-4 shrink-0 select-none text-muted-foreground">
              {line.change ? "+" : " "}
            </span>
            <span className="min-w-0 whitespace-pre-wrap break-all">{line.text}</span>
          </div>,
        );
        return rows;
      })}
    </pre>
  );
}

/** The review step for a systemd file: problems, the archive's files, and the unit the device installs. */
export function SystemdReview({ found }: { found: SystemdInspection }) {
  const tree = buildTree(found);
  const rewritten = found.lines.filter((line) => line.change === "rewritten").length;
  const added = found.lines.filter((line) => line.change === "added").length;
  return (
    <div className="space-y-4 text-sm">
      {found.problems.length > 0 ? (
        <div role="alert" className="rounded-md border border-ember/60 bg-ember/10 p-3">
          <p className="flex items-center gap-2 font-medium">
            <XCircle className="h-4 w-4 shrink-0 text-ember" aria-hidden />
            {found.problems.length === 1
              ? "Fix this before uploading:"
              : `Fix these ${found.problems.length} problems before uploading:`}
          </p>
          <ul className="mt-2 list-disc space-y-1 pl-6">
            {found.problems.map((problem) => (
              <li key={problem}>{problem}</li>
            ))}
          </ul>
        </div>
      ) : (
        <p className="flex items-center gap-2 font-medium">
          <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-500" aria-hidden />
          {found.kind === "bundle"
            ? `Ready: ${found.files.length} file${found.files.length === 1 ? "" : "s"} and ${found.unit_name}.`
            : `Ready: a unit file, installed as ${found.unit_name ?? "its file name"}.`}
        </p>
      )}
      {found.warnings.length > 0 && (
        <ul className="space-y-1">
          {found.warnings.map((warning) => (
            <li key={warning} className="flex items-start gap-2 text-muted-foreground">
              <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-400" aria-hidden />
              {warning}
            </li>
          ))}
        </ul>
      )}

      {found.kind === "bundle" && (found.files.length > 0 || found.unit_path) && (
        <section>
          <h3 className="font-medium">Files in {found.file_name}</h3>
          {found.app_dir && (
            <p className="text-xs text-muted-foreground">
              On the device: <code>{found.app_dir}/</code>, owned by root. Data:{" "}
              <code>{found.data_dir}</code>.
            </p>
          )}
          <ul
            role="tree"
            aria-label="Files in the archive"
            className="mt-2 max-h-56 overflow-auto rounded-md border border-border p-2"
          >
            {treeRows(tree, 0)}
          </ul>
        </section>
      )}

      {found.lines.length > 0 && (
        <section aria-label="Unit on the device">
          <h3 className="font-medium">
            {found.kind === "bundle" ? `${found.unit_name} as the device installs it` : "The unit"}
          </h3>
          {(rewritten > 0 || added > 0) && (
            <p className="text-xs text-muted-foreground">
              {rewritten > 0 &&
                `${rewritten} path${rewritten === 1 ? "" : "s"} written for the device`}
              {rewritten > 0 && added > 0 && ", "}
              {added > 0 && `${added} line${added === 1 ? "" : "s"} added`}.
            </p>
          )}
          <div className="mt-2">
            <UnitLines lines={found.lines} />
          </div>
        </section>
      )}
    </div>
  );
}
