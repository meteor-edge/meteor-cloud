import type { HubAppFile } from "@/api/hub";

/** The editor's quick fields are read from app.toml and written back to it, so the file is the only copy. */
export type ManifestKey = "title" | "summary" | "version";

const line = (key: string) =>
  new RegExp(`^([ \\t]*${key}[ \\t]*=[ \\t]*)("(?:[^"\\\\\\n]|\\\\.)*")(?!")`, "m");

function unquote(text: string): string {
  try {
    return JSON.parse(text) as string;
  } catch {
    return text.slice(1, -1); // an escape that only TOML has
  }
}

/** A `key = "value"` of the first part of app.toml, before any [table]; null when written another way. */
export function manifestValue(toml: string, key: ManifestKey): string | null {
  const found = line(key).exec(toml.split(/^[ \t]*\[/m, 1)[0]);
  return found ? unquote(found[2]) : null;
}

export function setManifestValue(toml: string, key: ManifestKey, value: string): string {
  const head = toml.split(/^[ \t]*\[/m, 1)[0];
  return (
    head.replace(line(key), (_, name: string) => name + JSON.stringify(value)) +
    toml.slice(head.length)
  );
}

const IMAGE = /^([ \t]*image[ \t]*=[ \t]*)("(?:[^"\\\n]|\\.)*")(?!")/gm;

/** The images of app.toml's services, in order. */
export function manifestImages(toml: string): string[] {
  return [...toml.matchAll(IMAGE)].map((match) => unquote(match[2]));
}

export function setManifestImage(toml: string, index: number, value: string): string {
  let at = -1;
  return toml.replace(IMAGE, (whole, name: string) =>
    ++at === index ? name + JSON.stringify(value) : whole,
  );
}

/**
 * "1.0-1" becomes "1.0-2". A built-in "1.0-1" becomes "1.0-1-1", then "1.0-1-2": newer than what
 * MeteorCloud has, and never the number of its own next version, "1.0-2".
 */
export function nextVersion(version: string, builtin = false): string {
  if (builtin) return `${version}-1`;
  const found = /^(.*-)(\d+)$/.exec(version);
  return found ? `${found[1]}${BigInt(found[2]) + 1n}` : `${version}-1`;
}

export function fileText(files: HubAppFile[], path: string): string {
  return files.find((file) => file.path === path)?.text ?? "";
}

export function withFile(files: HubAppFile[], path: string, text: string): HubAppFile[] {
  return files.map((file) => (file.path === path ? { path, text } : file));
}

/** app.toml first, then the texts, then the files the app uses. */
export function sortedPaths(files: HubAppFile[]): string[] {
  const rank = (path: string) => (path === "app.toml" ? 0 : path.includes("/") ? 2 : 1);
  return files.map((file) => file.path).sort((a, b) => rank(a) - rank(b) || a.localeCompare(b));
}
