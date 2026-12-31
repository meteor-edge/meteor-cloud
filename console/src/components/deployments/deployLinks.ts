import type { ArtifactKind, DeploymentArtifactBrief, WorkloadKind } from "@/api/fleet";
import { artifactVersionsPath } from "@/components/artifacts/artifactTypes";

const WORKLOAD_KINDS: readonly WorkloadKind[] = ["docker", "docker_compose", "os_update"];

/** The workload kind a device installs this artifact kind as; null when it is not deployable. */
export function workloadKindForArtifactKind(kind: ArtifactKind): WorkloadKind | null {
  return (WORKLOAD_KINDS as readonly string[]).includes(kind) ? (kind as WorkloadKind) : null;
}

/** systemd services from before they were removed: only rolled back and uninstalled. */
export function isRemovedKind(kind: string): boolean {
  return kind === "systemd";
}

/** One Deploy: its devices, progress, rollback and uninstall. */
export function deploymentPath(organizationId: string, deploymentId: string): string {
  return `/organizations/${organizationId}/deployments/${deploymentId}`;
}

/** Deployments list filtered to the Deploys of one artifact version. */
export function deploymentsForArtifactPath(organizationId: string, artifactId: string): string {
  return `/organizations/${organizationId}/deployments?artifact_id=${encodeURIComponent(artifactId)}`;
}

/** The Deploy wizard, with what is known already filled in. */
export function deployPath(
  organizationId: string,
  options: {
    artifactId?: string;
    deviceId?: string | null;
    /** A Deploy whose settings are taken over. */
    from?: string | null;
  },
): string {
  const query = new URLSearchParams({ deploy: "1" });
  if (options.artifactId) query.set("artifact_id", options.artifactId);
  if (options.deviceId) query.set("device_id", options.deviceId);
  if (options.from) query.set("from", options.from);
  return `/organizations/${organizationId}/deployments?${query}`;
}

/** The Deploy wizard opened with this artifact version (and device) picked. */
export function deployArtifactPath(
  organizationId: string,
  artifactId: string,
  deviceId?: string | null,
): string {
  return deployPath(organizationId, { artifactId, deviceId });
}

type Deployed = { id: string; metadata?: Record<string, unknown> };

/** The MeteorHub app this artifact is a version of: it is installed from there, with its form. */
export function hubSlugOf(artifact: Deployed): string | null {
  const slug = artifact.metadata?.hub_slug;
  return typeof slug === "string" ? slug : null;
}

/** Where this version gets onto devices: the Deploy wizard, or the app's page in MeteorHub. */
export function installPath(
  organizationId: string,
  artifact: Deployed,
  deviceId?: string | null,
): string {
  const slug = hubSlugOf(artifact);
  return slug
    ? `/organizations/${organizationId}/hub/${slug}`
    : deployArtifactPath(organizationId, artifact.id, deviceId);
}

/** An artifact version as the Deploy wizard shows it: what devices install and with which settings. */
export type Deployable = {
  id: string;
  name: string;
  version: string;
  kind: WorkloadKind;
  /** The artifact's install defaults, with the name the server gives when none is set. */
  spec: Record<string, unknown>;
};

/** Like the server: ``team/web`` runs as container (or project) ``web``. */
export function defaultWorkloadName(artifactName: string): string {
  const last = artifactName.split("/").pop()?.toLowerCase() ?? "";
  const cleaned = last.replace(/[^a-z0-9_.-]+/g, "-").replace(/^[-_.]+|[-_.]+$/g, "");
  return cleaned.slice(0, 63).replace(/[-_.]+$/g, "") || "app";
}

export function deployableOf(artifact: {
  id: string;
  name: string;
  version: string;
  kind: ArtifactKind;
  spec?: Record<string, unknown> | null;
}): Deployable | null {
  const kind = workloadKindForArtifactKind(artifact.kind);
  if (!kind) return null;
  const spec: Record<string, unknown> = { ...(artifact.spec ?? {}) };
  if (kind === "docker" && !spec.container_name)
    spec.container_name = defaultWorkloadName(artifact.name);
  if (kind === "docker_compose" && !spec.project_name)
    spec.project_name = defaultWorkloadName(artifact.name);
  return { id: artifact.id, name: artifact.name, version: artifact.version, kind, spec };
}

/** "web 1.4" for a Deploy's artifact version; the id while it is not loaded. */
export function deployedArtifactLabel(deployment: {
  artifact: DeploymentArtifactBrief | null;
  artifact_id: string;
}): string {
  return deployment.artifact
    ? `${deployment.artifact.name} ${deployment.artifact.version}`
    : deployment.artifact_id;
}

/** The artifact's versions page with this version shown. */
export function deployedArtifactPath(
  organizationId: string,
  artifact: DeploymentArtifactBrief,
): string {
  return artifactVersionsPath(organizationId, {
    kind: artifact.kind as ArtifactKind,
    name: artifact.name,
    version: artifact.version,
  });
}
