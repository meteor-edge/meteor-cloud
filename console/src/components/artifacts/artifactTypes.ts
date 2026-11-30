import type { Artifact, ArtifactKind } from "@/api/fleet";

/** Display order: OS images first since they are the primary artifact today. */
export const ARTIFACT_KINDS: ArtifactKind[] = [
  "os_image",
  "firmware",
  "docker",
  "docker_compose",
  "systemd",
  "configuration",
  "other",
];

export const ARTIFACT_KIND_LABELS: Record<ArtifactKind, string> = {
  os_image: "OS Image",
  firmware: "Firmware",
  docker: "Docker image tarball",
  docker_compose: "Docker Compose",
  systemd: "systemd",
  configuration: "Configuration",
  other: "Other",
};

export const ARTIFACT_KIND_SECTION_LABELS: Record<ArtifactKind, string> = {
  os_image: "OS Images",
  firmware: "Firmware",
  docker: "Docker tarballs",
  docker_compose: "Docker Compose",
  systemd: "systemd Units",
  configuration: "Configuration",
  other: "Other",
};

/** The file's SHA-256, or an image's manifest digest; empty when neither is known. */
export function artifactChecksum(artifact: Artifact): string {
  return artifact.checksum_sha256 ?? artifact.image_digest ?? "";
}

/** Device types of an artifact, also for a server from before artifacts could have several. */
export function artifactDeviceTypeIds(artifact: Artifact): string[] {
  return artifact.device_type_ids ?? (artifact.device_type_id ? [artifact.device_type_id] : []);
}
