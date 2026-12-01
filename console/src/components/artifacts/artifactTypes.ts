import type { Artifact, ArtifactKind } from "@/api/fleet";

/** Display order: what you deploy first; OS images last (flashed or updated, not deployed). */
export const ARTIFACT_KINDS: ArtifactKind[] = ["docker", "docker_compose", "systemd", "os_update", "os_image"];

/** Kinds made by uploading a file. Docker images come from registry pushes (or the API). */
export const UPLOAD_KINDS: ArtifactKind[] = ["docker_compose", "systemd", "os_update", "os_image"];

export const ARTIFACT_KIND_LABELS: Record<ArtifactKind, string> = {
  os_image: "OS Image",
  os_update: "OS update",
  docker: "Docker image",
  docker_compose: "Docker Compose",
  systemd: "systemd",
};

export const ARTIFACT_KIND_SECTION_LABELS: Record<ArtifactKind, string> = {
  os_image: "OS Images",
  os_update: "OS updates",
  docker: "Docker images",
  docker_compose: "Docker Compose",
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
  os_update: '{ "engine": "mender", "artifact_name": "meteor-os-2.0" }',
};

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

/** A spec as editable, indented JSON text; empty when there is none. */
export function specText(spec: Record<string, unknown> | null | undefined): string {
  return spec ? JSON.stringify(spec, null, 2) : "";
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

/** The page listing every version of one artifact; `version` filters to one. */
export function artifactVersionsPath(
  organizationId: string,
  artifact: { kind: ArtifactKind; name: string; version?: string },
): string {
  const base = `/organizations/${organizationId}/artifacts/${artifact.kind}/${encodeURIComponent(artifact.name)}`;
  return artifact.version ? `${base}?version=${encodeURIComponent(artifact.version)}` : base;
}
