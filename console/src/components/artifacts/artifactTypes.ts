import type { Artifact, ArtifactKind } from "@/api/fleet";

/** Display order: what you deploy first; OS images last (flashed or updated, not deployed). */
export const ARTIFACT_KINDS: ArtifactKind[] = [
  "docker",
  "docker_compose",
  "systemd",
  "os_update",
  "os_image",
];

/** Kinds made by uploading a file. Docker images come from registry pushes (or the API). */
// Stacks are built in the stack builder, not uploaded.
export const UPLOAD_KINDS: ArtifactKind[] = ["systemd", "os_update", "os_image"];

export const ARTIFACT_KIND_LABELS: Record<ArtifactKind, string> = {
  os_image: "OS Image",
  os_update: "OS update",
  docker: "Container",
  docker_compose: "Multi-container",
  systemd: "systemd",
};

export const ARTIFACT_KIND_SECTION_LABELS: Record<ArtifactKind, string> = {
  os_image: "OS Images",
  os_update: "OS updates",
  docker: "Containers",
  docker_compose: "Multi-container",
  systemd: "systemd Units",
};

/** The file's SHA-256, or an image's manifest digest; empty when neither is known. */
export function artifactChecksum(artifact: Artifact): string {
  return artifact.checksum_sha256 ?? artifact.image_digest ?? "";
}

/** Device types of an artifact, also for a server from before artifacts could have several. */
export function artifactDeviceTypeIds(artifact: Artifact): string[] {
  return artifact.device_type_ids ?? (artifact.device_type_id ? [artifact.device_type_id] : []);
}

/** Kinds a device installs as a workload; their install defaults (spec) can be set per version. */
export const SPEC_EXAMPLES: Partial<Record<ArtifactKind, string>> = {
  systemd: '{ "unit_name": "camera.service" }',
  docker: '{ "container_name": "web", "image": "web:1.0", "ports": ["8080:80"] }',
  docker_compose: '{ "project_name": "stack" }',
  // artifact_name and the boards are read from the .mender file; these are the optional rest.
  os_update: '{ "commit_timeout_seconds": 600, "min_agent_version": "0.6.0" }',
};

/** Files each upload kind takes: the file picker's filter (`accept`). */
export const UPLOAD_ACCEPT: Partial<Record<ArtifactKind, string>> = {
  os_update: ".mender",
  os_image: ".img,.xz,.gz,.zip,.zst,.bz2,.wic,.iso,.raw",
};

/**
 * Why `fileName` does not fit an upload of `kind`, or null. A .mender file is an OS update
 * (deployed over the air); a disk image is an OS image (flashed): each has its own tab.
 */
export function uploadKindProblem(kind: ArtifactKind, fileName: string): string | null {
  const mender = fileName.toLowerCase().endsWith(".mender");
  if (kind === "os_image" && mender) {
    return "A .mender file is an OS update, not an image to flash. Upload it under OS updates, where it can be deployed.";
  }
  if (kind === "os_update" && !mender) {
    return "An OS update is the .mender file that mender-convert made. An image to flash belongs under OS images; a Kairos image comes from the registry.";
  }
  return null;
}

/** The spec text as a JSON object, null when blank, or an error message. */
export function parseSpecText(
  text: string,
): { spec: Record<string, unknown> | null } | { error: string } {
  if (!text.trim()) return { spec: null };
  try {
    const value: unknown = JSON.parse(text);
    if (value && typeof value === "object" && !Array.isArray(value)) {
      return { spec: value as Record<string, unknown> };
    }
  } catch {
    // Reported below.
  }
  return { error: "Install defaults must be a JSON object." };
}

/**
 * A spec as editable, indented JSON text; empty when there is none. A bundle's `files` are left
 * out: they describe the content (written by the server from the upload), not a setting.
 */
export function specText(spec: Record<string, unknown> | null | undefined): string {
  if (!spec) return "";
  const settings = Object.fromEntries(Object.entries(spec).filter(([key]) => key !== "files"));
  return JSON.stringify(settings, null, 2);
}

/**
 * The next version after `version`: its last number goes up by one, keeping leading zeros
 * ("1.4.0" → "1.4.1", "v3" → "v4", "2026.01.09" → "2026.01.10"). Empty when it has no number.
 */
export function suggestNextVersion(version: string | null | undefined): string {
  if (!version) return "";
  const match = /^(.*?)(\d+)(\D*)$/.exec(version);
  if (!match) return "";
  const [, head, digits, tail] = match;
  const next = String(Number(digits) + 1).padStart(digits.length, "0");
  return `${head}${next}${tail}`;
}

/** Whether a version has a number in it: an image tag like "latest" does not. */
export function hasVersionNumber(version: string): boolean {
  return /\d/.test(version);
}

/** Whether ``version`` is already one of ``versions`` (versions are unique regardless of case). */
export function versionTaken(version: string, versions: readonly string[]): boolean {
  const wanted = version.trim().toLowerCase();
  return versions.some((item) => item.toLowerCase() === wanted);
}

/** Numbers in a version compared as numbers: 1.10 is after 1.9, 10 after 9. */
function compareVersions(a: string, b: string): number {
  return a.localeCompare(b, undefined, { numeric: true, sensitivity: "base" });
}

/**
 * The next free version after the highest numbered one ("1.0.3" → "1.0.4", "7" → "8"), "1" when
 * there is none; counted further while taken, so it is never a duplicate.
 */
export function nextFreeVersion(versions: readonly string[]): string {
  const numbered = versions.filter(hasVersionNumber).sort(compareVersions);
  let candidate = numbered.length ? suggestNextVersion(numbered[numbered.length - 1]) : "1";
  for (let guard = 0; versionTaken(candidate, versions) && guard < 1000; guard += 1) {
    candidate = suggestNextVersion(candidate);
  }
  return candidate;
}

/** The page listing every version of one artifact; `version` filters to one. */
export function artifactVersionsPath(
  organizationId: string,
  artifact: { kind: ArtifactKind; name: string; version?: string },
): string {
  const base = `/organizations/${organizationId}/artifacts/${artifact.kind}/${encodeURIComponent(artifact.name)}`;
  return artifact.version ? `${base}?version=${encodeURIComponent(artifact.version)}` : base;
}
