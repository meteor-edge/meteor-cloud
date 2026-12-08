import type { StackHostAccess } from "@/components/fleet/StackHostAccessCard";

/**
 * Host access of a single container (Run an app), with the same syntax and rules as a stack
 * service's (StackService and host_access_problem on the server, which has the last word).
 */
export type HostAccessSettings = { devices: string[]; binds: string[]; privileged: boolean };

type Need = { kind: "device" | "host_path" | "privileged"; value: string };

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

function needs(settings: HostAccessSettings): Need[] {
  return [
    ...settings.devices.map((entry) => ({ kind: "device" as const, value: entry.split(":")[0] })),
    ...settings.binds.map((entry) => ({
      kind: "host_path" as const,
      value: entry.split(":")[0].replace(/\/+$/, ""),
    })),
    ...(settings.privileged ? [{ kind: "privileged" as const, value: "" }] : []),
  ];
}

function under(path: string, directory: string): boolean {
  return directory === "/" || path === directory || path.startsWith(`${directory}/`);
}

/**
 * Which setting of the device type is missing for these settings, or null when it allows them.
 * typeName null: the device has no device type, which allows nothing.
 */
export function hostAccessProblem(
  settings: HostAccessSettings,
  access: StackHostAccess | null,
  typeName: string | null,
): string | null {
  const wanted = needs(settings);
  if (wanted.length === 0) return null;
  if (access === null || typeName === null) {
    return "This device has no device type, so it may not use devices, host paths or privileged mode. Give it a device type that allows them.";
  }
  const where = `in the Host access settings of device type ${typeName}`;
  for (const need of wanted) {
    if (
      need.kind === "device" &&
      !access.devices.some(
        (allowed) =>
          need.value === allowed ||
          (allowed.endsWith("*") && need.value.startsWith(allowed.slice(0, -1))),
      )
    ) {
      return `${need.value} is not allowed. Add it (or a family such as /dev/video*) to Devices ${where}.`;
    }
    if (
      need.kind === "host_path" &&
      !access.host_paths.some((allowed) => under(need.value, allowed))
    ) {
      return `Mounting ${need.value} is not allowed. Add it (or a directory above it) to Host paths ${where}.`;
    }
    if (need.kind === "privileged" && !access.privileged) {
      return `Privileged containers are not allowed. Turn on "Allow privileged containers" ${where}.`;
    }
  }
  return null;
}
