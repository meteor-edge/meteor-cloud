import type { ArtifactKind, ReleaseKind } from "@/api/fleet";

/** The artifact kind each release kind installs. */
export const ARTIFACT_KIND_FOR_RELEASE: Record<ReleaseKind, ArtifactKind> = {
  systemd: "systemd",
  docker: "docker",
  docker_compose: "docker_compose",
};

/** The release kind that can install an artifact of this kind, if any. */
export function releaseKindForArtifactKind(type: ArtifactKind): ReleaseKind | null {
  const match = (Object.keys(ARTIFACT_KIND_FOR_RELEASE) as ReleaseKind[]).find(
    (kind) => ARTIFACT_KIND_FOR_RELEASE[kind] === type,
  );
  return match ?? null;
}

export function releasesForArtifactPath(organizationId: string, artifactId: string): string {
  return `/organizations/${organizationId}/releases?artifact_id=${encodeURIComponent(artifactId)}`;
}

export function createReleaseFromArtifactPath(organizationId: string, artifactId: string): string {
  return `/organizations/${organizationId}/releases?create=1&artifact_id=${encodeURIComponent(artifactId)}`;
}

/** Releases list searched to one release name (all its versions). */
export function releasePath(organizationId: string, release: { name: string }): string {
  return `/organizations/${organizationId}/releases?search=${encodeURIComponent(release.name)}`;
}

export function deploymentsForReleasePath(organizationId: string, releaseId: string): string {
  return `/organizations/${organizationId}/deployments?release_id=${encodeURIComponent(releaseId)}`;
}

export function artifactPath(
  organizationId: string,
  artifact: { kind: ArtifactKind; name: string; version?: string },
): string {
  const query = new URLSearchParams({ kind: artifact.kind, search: artifact.name });
  if (artifact.version) query.set("version", artifact.version);
  return `/organizations/${organizationId}/artifacts?${query.toString()}`;
}
