// Host access of a single container, with the syntax of a stack service's (StackService on the server).
const DEVICE_RE = /^\/dev\/[A-Za-z0-9._/-]+(:\/dev\/[A-Za-z0-9._/-]+)?(:[rwm]{1,3})?$/;
const BIND_RE = /^(\/[^:\s]*):(\/[^:\s]+)(:ro|:rw)?$/;

export function lines(text: string): string[] {
  return text
    .split("\n")
    .map((line) => line.trim())
    .filter(Boolean);
}

/** Why a device entry is not valid, or null. */
export function deviceProblem(entry: string): string | null {
  if (!DEVICE_RE.test(entry) || entry.split("/").includes("..")) {
    return `${entry} is not /dev/name or /dev/name:/dev/name[:rwm].`;
  }
  return null;
}

/** Why a host path entry is not valid, or null. */
export function bindProblem(entry: string): string | null {
  const match = BIND_RE.exec(entry);
  if (
    entry.includes("$") ||
    !match ||
    [match[1], match[2]].some((p) => p.split("/").includes(".."))
  ) {
    return `${entry} is not /path/on/device:/path/in/container (or :ro).`;
  }
  const target = match[2].replace(/\/+$/, "");
  if ((match[1].replace(/\/+$/, "") || "/") === "/") {
    return "The device's whole file system cannot be mounted.";
  }
  if (!target || target === "/run" || target.startsWith("/run/secrets")) {
    return `Nothing can be mounted at ${match[2]}.`;
  }
  return null;
}
