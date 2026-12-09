import { CopyPlus, Download, Rocket, Trash2 } from "lucide-react";
import { Link } from "react-router-dom";

import type { Artifact } from "@/api/fleet";
import {
  ARTIFACT_KIND_LABELS,
  artifactChecksum,
  artifactDeviceTypeIds,
} from "@/components/artifacts/artifactTypes";
import {
  deployArtifactPath,
  deploymentsForArtifactPath,
  workloadKindForArtifactKind,
} from "@/components/deployments/deployLinks";
import { Button } from "@/components/ui/button";
import { formatBytes, formatDateTime, formatRelativeTime } from "@/lib/utils";

type ArtifactTableProps = {
  artifacts: Artifact[];
  canManage: boolean;
  onDownload: (artifact: Artifact) => void;
  onDelete: (artifact: Artifact) => void;
  /** Set to show the Meteor Imager column (OS images listed publicly, no login). */
  onTogglePublished?: (artifact: Artifact) => void;
  /** Owners and admins only; others see the column read-only. */
  canPublish?: boolean;
  /** Omit on pages already scoped to one type / one device type. */
  showType?: boolean;
  deviceTypeNames?: Map<string, string>;
  /** Set to let managers change which device types an artifact is for. */
  onEditDeviceTypes?: (artifact: Artifact) => void;
  emptyMessage?: string;
  /** Set to show each version's Deploys and a Deploy action. */
  organizationId?: string;
  /** Set to show how many devices have each version installed. */
  showDevices?: boolean;
  /** Marks this artifact as the latest version. */
  latestId?: string;
  /** Set to offer "New version with changed settings" (same file, no upload) to managers. */
  onNewVersion?: (artifact: Artifact) => void;
  /** Who may start a Deploy (deployment.create); defaults to canManage. */
  canDeploy?: boolean;
};

export function ArtifactTable({
  artifacts,
  canManage,
  onDownload,
  onDelete,
  onTogglePublished,
  canPublish = false,
  showType = false,
  deviceTypeNames,
  onEditDeviceTypes,
  emptyMessage = "No artifacts yet.",
  organizationId,
  showDevices = false,
  latestId,
  onNewVersion,
  canDeploy,
}: ArtifactTableProps) {
  const showDeploys = Boolean(organizationId);
  const showImager = Boolean(onTogglePublished);
  // With both, the device type goes under the type label to keep the table narrow.
  const deviceTypeColumn = Boolean(deviceTypeNames) && !showType;
  const columnCount =
    6 +
    (showType ? 1 : 0) +
    (deviceTypeColumn ? 1 : 0) +
    (showDeploys ? 1 : 0) +
    (showDevices ? 1 : 0) +
    (showImager ? 1 : 0);
  const deviceTypeLabel = (artifact: Artifact) => {
    const ids = artifactDeviceTypeIds(artifact);
    const label =
      ids.length === 0 ? "Any device" : ids.map((id) => deviceTypeNames?.get(id) ?? "—").join(", ");
    if (!canManage || !onEditDeviceTypes) {
      return label;
    }
    return (
      <button
        type="button"
        className="text-left underline decoration-dotted underline-offset-2 hover:text-foreground"
        title="Change device types"
        aria-label={`Change device types of ${artifact.name} ${artifact.version}: ${label}`}
        onClick={() => onEditDeviceTypes(artifact)}
      >
        {label}
      </button>
    );
  };

  return (
    <div className="overflow-x-auto rounded-lg border border-border bg-card shadow-glow">
      <table className="min-w-full text-left text-sm">
        <thead className="border-b border-border bg-background text-xs uppercase tracking-wide text-muted-foreground">
          <tr>
            <th className="px-3 py-3 font-semibold">Name</th>
            <th className="px-3 py-3 font-semibold">Version</th>
            {showType && <th className="px-3 py-3 font-semibold">Type</th>}
            {deviceTypeColumn && <th className="px-3 py-3 font-semibold">Device Type</th>}
            <th className="px-3 py-3 font-semibold">Size</th>
            <th className="hidden px-3 py-3 font-semibold 2xl:table-cell">SHA-256</th>
            <th className="px-3 py-3 font-semibold">Uploaded</th>
            {showDevices && <th className="px-3 py-3 font-semibold">Running on</th>}
            {showDeploys && <th className="px-3 py-3 font-semibold">Deploys</th>}
            {showImager && (
              <th className="px-3 py-3 font-semibold" title="Listed and downloadable without login">
                Meteor Imager
              </th>
            )}
            <th className="px-3 py-3 text-right font-semibold">Actions</th>
          </tr>
        </thead>
        <tbody>
          {artifacts.length === 0 && (
            <tr>
              <td className="px-4 py-6 text-center text-muted-foreground" colSpan={columnCount}>
                {emptyMessage}
              </td>
            </tr>
          )}
          {artifacts.map((artifact) => {
            const deployCount = artifact.deployment_count ?? 0;
            const workloadKind = workloadKindForArtifactKind(artifact.kind);
            return (
              <tr key={artifact.id} className="border-b border-border align-top">
                <td className="min-w-[11rem] max-w-[15rem] px-3 py-3">
                  <p className="break-words font-medium">{artifact.name}</p>
                  {artifact.file_name && artifact.file_name !== artifact.name && (
                    <p
                      className="truncate text-xs text-muted-foreground"
                      title={artifact.file_name}
                    >
                      {artifact.file_name}
                    </p>
                  )}
                  {artifact.image_ref && (
                    <p
                      className="truncate font-mono text-xs text-muted-foreground"
                      title={artifact.image_digest ?? artifact.image_ref}
                    >
                      {artifact.image_ref}
                    </p>
                  )}
                  {artifact.description && (
                    <p
                      className="mt-1 line-clamp-2 text-xs text-muted-foreground"
                      title={artifact.description}
                    >
                      {artifact.description}
                    </p>
                  )}
                </td>
                <td className="whitespace-nowrap px-3 py-3 font-mono text-xs">
                  {artifact.version}
                  {artifact.tag_moved_at && (
                    <span
                      className="ml-2 rounded-full bg-muted px-2 py-0.5 font-sans text-[11px] font-medium text-muted-foreground"
                      title={`The tag was pushed again with other content on ${formatDateTime(artifact.tag_moved_at)}. This version is still deployable.`}
                    >
                      tag moved
                    </span>
                  )}
                  {artifact.id === latestId && (
                    <span className="ml-2 rounded-full bg-muted px-2 py-0.5 font-sans text-[11px] font-medium text-muted-foreground">
                      latest
                    </span>
                  )}
                </td>
                {showType && (
                  <td className="whitespace-nowrap px-3 py-3 text-muted-foreground">
                    <p>{ARTIFACT_KIND_LABELS[artifact.kind]}</p>
                    {deviceTypeNames && (
                      <p className="max-w-[14rem] whitespace-normal text-xs">
                        {deviceTypeLabel(artifact)}
                      </p>
                    )}
                  </td>
                )}
                {deviceTypeColumn && (
                  <td className="max-w-[14rem] px-3 py-3 text-muted-foreground">
                    {deviceTypeLabel(artifact)}
                  </td>
                )}
                <td className="px-3 py-3 whitespace-nowrap text-muted-foreground">
                  {formatBytes(artifact.size_bytes)}
                </td>
                <td className="hidden px-3 py-3 2xl:table-cell">
                  {artifactChecksum(artifact) ? (
                    <code className="font-mono text-xs" title={artifactChecksum(artifact)}>
                      {artifactChecksum(artifact)
                        .replace(/^sha256:/, "")
                        .slice(0, 12)}
                      …
                    </code>
                  ) : (
                    <span className="text-muted-foreground">—</span>
                  )}
                </td>
                <td
                  className="px-3 py-3 whitespace-nowrap text-muted-foreground"
                  title={formatDateTime(artifact.created_at)}
                >
                  {formatRelativeTime(artifact.created_at)}
                </td>
                {showDevices && (
                  <td className="px-3 py-3 whitespace-nowrap text-muted-foreground">
                    {devicesLabel(artifact.device_count ?? 0)}
                  </td>
                )}
                {organizationId && (
                  <td className="px-3 py-3 whitespace-nowrap">
                    {deployCount > 0 ? (
                      <Link
                        to={deploymentsForArtifactPath(organizationId, artifact.id)}
                        className="text-link hover:underline"
                      >
                        {deployCount} deploy{deployCount === 1 ? "" : "s"}
                      </Link>
                    ) : (
                      <span className="text-muted-foreground">
                        {workloadKind ? "Not deployed" : "—"}
                      </span>
                    )}
                  </td>
                )}
                {onTogglePublished && (
                  <td className="px-3 py-3 whitespace-nowrap">
                    {artifact.kind === "os_image" ? (
                      <label className="flex items-center gap-2 text-sm">
                        <input
                          type="checkbox"
                          checked={Boolean(artifact.published)}
                          disabled={!canPublish}
                          aria-label={`Show ${artifact.name} ${artifact.version} in Meteor Imager`}
                          onChange={() => onTogglePublished(artifact)}
                        />
                        <span className="text-muted-foreground">
                          {artifact.published ? "Shown" : "Hidden"}
                        </span>
                      </label>
                    ) : (
                      <span className="text-muted-foreground">—</span>
                    )}
                  </td>
                )}
                <td className="px-3 py-3">
                  {/* Icon buttons stay right-aligned so they line up across rows. */}
                  <div className="flex items-center justify-end gap-1.5 whitespace-nowrap">
                    {(canDeploy ?? canManage) && organizationId && workloadKind === "os_update" && (
                      <Button size="sm" asChild>
                        <Link
                          to={deployArtifactPath(organizationId, artifact.id)}
                          aria-label={`Deploy OS update ${artifact.name} ${artifact.version}`}
                        >
                          <Rocket className="mr-1.5 h-4 w-4" aria-hidden />
                          Deploy OS update
                        </Link>
                      </Button>
                    )}
                    {(canDeploy ?? canManage) &&
                      organizationId &&
                      workloadKind &&
                      workloadKind !== "os_update" && (
                        <Button variant="outline" size="sm" className="h-8 w-8 p-0" asChild>
                          <Link
                            to={deployArtifactPath(organizationId, artifact.id)}
                            aria-label={`Deploy ${artifact.name} ${artifact.version}`}
                            title="Deploy"
                          >
                            <Rocket className="h-4 w-4" aria-hidden />
                          </Link>
                        </Button>
                      )}
                    {canManage && onNewVersion && (
                      <Button
                        variant="outline"
                        size="sm"
                        className="h-8 w-8 p-0"
                        aria-label={`New version of ${artifact.name} from ${artifact.version}`}
                        title="New version with changed settings (same file)"
                        onClick={() => onNewVersion(artifact)}
                      >
                        <CopyPlus className="h-4 w-4" aria-hidden />
                      </Button>
                    )}
                    {/* Images have no file: they are pulled from the registry. */}
                    {(artifact.source ?? "file") === "file" && (
                      <Button
                        variant="outline"
                        size="sm"
                        className="h-8 w-8 p-0"
                        aria-label={`Download ${artifact.name} ${artifact.version}`}
                        title="Download"
                        onClick={() => onDownload(artifact)}
                      >
                        <Download className="h-4 w-4" aria-hidden />
                      </Button>
                    )}
                    {canManage && (
                      <Button
                        variant="outline"
                        size="sm"
                        className="h-8 w-8 p-0 text-muted-foreground hover:border-flare hover:text-flare"
                        disabled={deployCount > 0}
                        aria-label={`Delete ${artifact.name} ${artifact.version}`}
                        title={
                          deployCount > 0
                            ? "This version was deployed; it is kept for the deploy history and rollbacks."
                            : "Delete"
                        }
                        onClick={() => onDelete(artifact)}
                      >
                        <Trash2 className="h-4 w-4" aria-hidden />
                      </Button>
                    )}
                  </div>
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

/** "3 devices", "1 device", or "—" for none. */
export function devicesLabel(count: number): string {
  if (count === 0) return "—";
  return `${count} device${count === 1 ? "" : "s"}`;
}
