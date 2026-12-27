/**
 * Stack files: what the builder's Upload stack tab edits, and the checks shown before save.
 *
 * A stack ships these next to compose.yaml; services mount them with "./path:/in/container".
 * Files loaded from the version being edited are `keep`: the server copies them, so binary
 * files are never sent back. Editing a kept text file sends its new content.
 */
import type { StackFileInfo, StackFilePayload } from "@/api/fleet";
import type { StackService } from "@/lib/stackCompose";

export type BundleFile = {
  path: string;
  size_bytes: number;
  sha256?: string;
  /** Text content for text files; null for binary files (shown read-only). */
  text: string | null;
  /** Content of a binary file added here or imported. */
  content_base64?: string;
  /** Unchanged from the version the builder started from: copied by the server. */
  keep?: boolean;
};

/** Shown on the app's page instead of being sent to devices, unless a service mounts them. */
export const PAGE_FILES: readonly string[] = ["README.md", "icon.svg"];

export type BundleCheck = { errors: string[]; warnings: string[] };

const RESERVED = new Set([
  "compose.yaml",
  "compose.yml",
  "docker-compose.yml",
  "docker-compose.yaml",
]);
const PART = /^[A-Za-z0-9_@+=,.-][A-Za-z0-9_ @+=,.~-]*$/;

/** Why `path` cannot be a stack file, or null. Mirrors the server's rule. */
export function bundlePathProblem(path: string): string | null {
  if (!path || path.length > 255) return "A file path has 1 to 255 characters.";
  if (path.startsWith("/") || path.includes("\\") || path.includes(":"))
    return "Give a path relative to the stack, with / between folders (nginx/nginx.conf).";
  const parts = path.split("/");
  if (parts.some((part) => part === "" || part === "." || part === ".."))
    return "A file path has no empty, . or .. parts.";
  if (parts.some((part) => !PART.test(part) || part.endsWith(" ")))
    return "Use letters, digits, spaces and . _ - @ + = , ~ in file names.";
  if (RESERVED.has(path)) return "The stack's Compose file is written there; pick another name.";
  return null;
}

/** "nginx" from "./nginx/:/etc/nginx:ro". */
export function mountSource(entry: string): string {
  return entry.split(":", 1)[0].replace(/^\.\//, "").replace(/\/+$/, "");
}

/** Every file and every folder that holds one, for the mount picker. */
export function bundleChoices(files: BundleFile[]): { path: string; folder: boolean }[] {
  const folders = new Set<string>();
  for (const file of files) {
    const parts = file.path.split("/");
    for (let end = 1; end < parts.length; end += 1) folders.add(parts.slice(0, end).join("/"));
  }
  return [
    ...[...folders].map((path) => ({ path, folder: true })),
    ...files.map((file) => ({ path: file.path, folder: false })),
  ].sort((a, b) => (a.path < b.path ? -1 : a.path > b.path ? 1 : 0));
}

/** Mounts with no file, unused files and host paths: errors stop the save, warnings do not. */
export function checkBundle(services: StackService[], files: BundleFile[]): BundleCheck {
  const errors: string[] = [];
  const warnings: string[] = [];
  const choices = new Set(bundleChoices(files).map((choice) => choice.path));
  const sources = new Set<string>();
  for (const service of services) {
    for (const entry of service.files ?? []) {
      const source = mountSource(entry);
      sources.add(source);
      if (!choices.has(source))
        errors.push(
          `${service.name}: ./${source} is not in the stack's files. Add it to the zip at that path, next to compose.yaml.`,
        );
    }
    for (const entry of service.binds ?? []) {
      warnings.push(
        `${service.name}: ${entry.split(":", 1)[0]} is a path on the device, not a file of the stack: every device must have it.`,
      );
    }
  }
  for (const file of files) {
    const problem = bundlePathProblem(file.path);
    if (problem) errors.push(`${file.path}: ${problem}`);
    const used = [...sources].some(
      (source) => file.path === source || file.path.startsWith(`${source}/`),
    );
    if (!used && !PAGE_FILES.includes(file.path))
      warnings.push(
        `${file.path} is not mounted into any service: devices get it, but nothing reads it.`,
      );
  }
  return { errors, warnings };
}

/** UTF-8 text as base64. */
export function textToBase64(text: string): string {
  const bytes = new TextEncoder().encode(text);
  let binary = "";
  for (let at = 0; at < bytes.length; at += 0x8000) {
    binary += String.fromCharCode(...bytes.subarray(at, at + 0x8000));
  }
  return btoa(binary);
}

/** A file picked from the computer: text when it is small UTF-8, else binary. */
export async function readLocalFile(file: File, path: string): Promise<BundleFile> {
  const buffer = new Uint8Array(await file.arrayBuffer());
  let text: string | null = null;
  if (buffer.length <= 256 * 1024 && !buffer.includes(0)) {
    try {
      text = new TextDecoder("utf-8", { fatal: true }).decode(buffer);
    } catch {
      text = null;
    }
  }
  if (text !== null) return { path, size_bytes: buffer.length, text };
  let binary = "";
  for (let at = 0; at < buffer.length; at += 0x8000) {
    binary += String.fromCharCode(...buffer.subarray(at, at + 0x8000));
  }
  return { path, size_bytes: buffer.length, text: null, content_base64: btoa(binary) };
}

/** Files of a saved version: kept until edited. */
export function filesFromVersion(infos: StackFileInfo[]): BundleFile[] {
  return infos.map((info) => ({
    path: info.path,
    size_bytes: info.size_bytes,
    sha256: info.sha256,
    text: info.text,
    keep: true,
  }));
}

/** Files of an imported archive: sent with the save. */
export function filesFromImport(infos: StackFileInfo[]): BundleFile[] {
  return infos.map((info) => ({
    path: info.path,
    size_bytes: info.size_bytes,
    sha256: info.sha256,
    text: info.text,
    content_base64: info.text === null ? (info.content_base64 ?? undefined) : undefined,
  }));
}

/** What a save sends: kept files by path, the rest with their content. */
export function filesPayload(
  files: BundleFile[],
  fromId: string | null,
): { files?: StackFilePayload[]; files_from?: string } {
  if (!files.length) return {};
  const out = files.map((file): StackFilePayload => {
    if (file.keep && fromId) return { path: file.path, keep: true };
    if (file.text !== null) return { path: file.path, content_base64: textToBase64(file.text) };
    return { path: file.path, content_base64: file.content_base64 ?? "" };
  });
  return out.some((file) => file.keep) && fromId
    ? { files: out, files_from: fromId }
    : { files: out };
}
