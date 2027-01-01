import { makeZip } from "@/lib/zip";

/** A file of a picked or dropped folder, with its path from that folder on. */
export type FolderFile = { path: string; file: File };

// Never part of an app, and often thousands of files.
const SKIPPED = new Set([".git", "node_modules", "__pycache__", ".venv", "__MACOSX", ".DS_Store"]);
const COMPOSE = /^(docker-)?compose\.ya?ml$/;
// The server's limits (STACK_BUNDLE_*) are lower; this keeps the browser from reading a home folder.
const MAX_FILES = 1000;
const MAX_BYTES = 100 * 1024 * 1024;

const skipped = (path: string) => path.split("/").some((part) => SKIPPED.has(part));

/** Files of an <input webkitdirectory>. */
export function pickedFiles(list: FileList | null): FolderFile[] {
  return [...(list ?? [])]
    .map((file) => ({ path: file.webkitRelativePath || file.name, file }))
    .filter((item) => !skipped(item.path));
}

async function walk(entry: FileSystemEntry, out: FolderFile[]): Promise<void> {
  const path = entry.fullPath.replace(/^\//, "");
  if (skipped(path)) return;
  if (out.length > MAX_FILES) return;
  if (entry.isFile) {
    const file = await new Promise<File>((resolve, reject) =>
      (entry as FileSystemFileEntry).file(resolve, reject),
    );
    out.push({ path, file });
    return;
  }
  const reader = (entry as FileSystemDirectoryEntry).createReader();
  // A folder is read in batches of 100, until an empty one.
  for (;;) {
    const batch = await new Promise<FileSystemEntry[]>((resolve, reject) =>
      reader.readEntries(resolve, reject),
    );
    if (batch.length === 0) return;
    for (const child of batch) await walk(child, out);
  }
}

/** Everything that was dropped: files as they are, folders with all that is in them. */
export async function droppedFiles(transfer: DataTransfer): Promise<FolderFile[]> {
  // The entries are gone after the first await: take them all now.
  const entries = [...transfer.items].map((item) => item.webkitGetAsEntry?.() ?? null);
  if (entries.every((entry) => entry === null))
    return [...transfer.files].map((file) => ({ path: file.name, file }));
  const out: FolderFile[] = [];
  for (const entry of entries) if (entry) await walk(entry, out);
  return out;
}

export const isArchive = (name: string) => /\.(zip|tar\.gz|tgz)$/i.test(name);

/** One zip, or files with a compose.yaml: an app by itself, not files to add to one. */
export function isWholeApp(files: FolderFile[]): boolean {
  return (
    (files.length === 1 && isArchive(files[0].path)) ||
    files.some((item) => COMPOSE.test(item.path.split("/").pop() ?? ""))
  );
}

/** Why this is too much to read into the browser, in words, or null. */
export function sizeProblem(count: number, bytes: number): string | null {
  if (count > MAX_FILES)
    return `The folder has more than ${MAX_FILES} files. Pick the folder that has only the app's compose.yaml and its files.`;
  if (bytes > MAX_BYTES) return "The folder is too large. Put big files into an image or a volume.";
  return null;
}

/** Why these files are not an app yet, in words, or null. */
export function folderProblem(files: FolderFile[]): string | null {
  if (files.length === 0) return "The folder is empty.";
  const tooMuch = sizeProblem(
    files.length,
    files.reduce((sum, item) => sum + item.file.size, 0),
  );
  if (tooMuch) return tooMuch;
  const names = files.map((item) => item.path.split("/").pop() ?? "");
  if (names.some((name) => COMPOSE.test(name))) return null;
  if (names.includes("Dockerfile"))
    return "This folder builds an image, and devices only download images. Build it, push it to your registry, and it becomes an app by itself.";
  return "There is no compose.yaml in the folder. It says which containers the app has; download the example to see one.";
}

/** The archive to import: the one zip that was given, or the files as a zip. */
export async function folderArchive(files: FolderFile[]): Promise<File> {
  if (files.length === 1 && isArchive(files[0].path)) return files[0].file;
  const problem = folderProblem(files);
  if (problem) throw new Error(problem);
  const entries = await Promise.all(
    files.map(async ({ path, file }) => ({ path, data: new Uint8Array(await file.arrayBuffer()) })),
  );
  const top = files[0].path.includes("/") ? files[0].path.split("/")[0] : "app";
  return makeZip(entries, `${top}.zip`);
}
