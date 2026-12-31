import { Rocket, Trash2, Upload } from "lucide-react";
import type { ReactNode } from "react";
import { Link } from "react-router-dom";

import type { ArtifactPackage } from "@/api/fleet";
import { devicesLabel } from "@/components/artifacts/ArtifactTable";
import { ARTIFACT_KIND_LABELS, artifactVersionsPath } from "@/components/artifacts/artifactTypes";
import { deployArtifactPath } from "@/components/deployments/deployLinks";
import { Button } from "@/components/ui/button";
import { formatDateTime, formatRelativeTime } from "@/lib/utils";

type ArtifactPackageTableProps = {
  organizationId: string;
  packages: ArtifactPackage[];
  canManage: boolean;
  /** Who may start a Deploy: offers "Deploy OS update" (the latest version) on OS updates. */
  canDeploy?: boolean;
  /** Omit the kind column on a page already scoped to one kind. */
  showKind?: boolean;
  onUploadVersion: (pkg: ArtifactPackage) => void;
  /** Delete the artifact with all its versions. */
  onDelete?: (pkg: ArtifactPackage) => void;
  emptyMessage?: ReactNode;
};

/** One row per artifact (kind + name): its latest version, how many versions, where it runs. */
export function ArtifactPackageTable({
  organizationId,
  packages,
  canManage,
  canDeploy = false,
  showKind = true,
  onUploadVersion,
  onDelete,
  emptyMessage = "No artifacts yet.",
}: ArtifactPackageTableProps) {
  const showActions = canManage || (canDeploy && packages.some((pkg) => pkg.kind === "os_update"));
  const columnCount = 5 + (showKind ? 1 : 0) + (showActions ? 1 : 0);
  return (
    <div className="overflow-x-auto rounded-lg border border-border bg-card shadow-glow">
      <table className="min-w-full text-left text-sm">
        <thead className="border-b border-border bg-background text-xs uppercase tracking-wide text-muted-foreground">
          <tr>
            <th className="px-3 py-3 font-semibold">Name</th>
            {showKind && <th className="px-3 py-3 font-semibold">Kind</th>}
            <th className="px-3 py-3 font-semibold">Latest</th>
            <th className="px-3 py-3 font-semibold">Versions</th>
            <th className="px-3 py-3 font-semibold">Running on</th>
            <th className="px-3 py-3 font-semibold">Updated</th>
            {showActions && <th className="px-3 py-3 text-right font-semibold">Actions</th>}
          </tr>
        </thead>
        <tbody>
          {packages.length === 0 && (
            <tr>
              <td className="px-4 py-6 text-center text-muted-foreground" colSpan={columnCount}>
                {emptyMessage}
              </td>
            </tr>
          )}
          {packages.map((pkg) => {
            const path = artifactVersionsPath(organizationId, pkg);
            return (
              <tr key={`${pkg.kind}/${pkg.name}`} className="border-b border-border align-top">
                <td className="min-w-[11rem] max-w-[18rem] px-3 py-3">
                  <Link to={path} className="break-words font-medium text-link hover:underline">
                    {pkg.name}
                  </Link>
                  {pkg.latest.description && (
                    <p
                      className="mt-1 line-clamp-2 text-xs text-muted-foreground"
                      title={pkg.latest.description}
                    >
                      {pkg.latest.description}
                    </p>
                  )}
                </td>
                {showKind && (
                  <td className="whitespace-nowrap px-3 py-3 text-muted-foreground">
                    {ARTIFACT_KIND_LABELS[pkg.kind]}
                  </td>
                )}
                <td className="whitespace-nowrap px-3 py-3 font-mono text-xs">
                  {pkg.latest.version}
                </td>
                <td className="whitespace-nowrap px-3 py-3">
                  <Link to={path} className="text-link hover:underline">
                    {pkg.version_count}
                  </Link>
                </td>
                <td className="whitespace-nowrap px-3 py-3 text-muted-foreground">
                  {devicesLabel(pkg.device_count)}
                </td>
                <td
                  className="whitespace-nowrap px-3 py-3 text-muted-foreground"
                  title={formatDateTime(pkg.latest.created_at)}
                >
                  {formatRelativeTime(pkg.latest.created_at)}
                </td>
                {showActions && (
                  <td className="px-3 py-3">
                    <div className="flex items-center justify-end gap-2">
                      {canDeploy && pkg.kind === "os_update" && (
                        <Button variant="outline" size="sm" className="h-8 w-8 p-0" asChild>
                          <Link
                            to={deployArtifactPath(organizationId, pkg.latest.id)}
                            aria-label={`Deploy OS update ${pkg.name} ${pkg.latest.version}`}
                            title={`Deploy OS update ${pkg.latest.version}`}
                          >
                            <Rocket className="h-4 w-4" aria-hidden />
                          </Link>
                        </Button>
                      )}
                      {!canManage ? null : pkg.kind === "docker_compose" ? (
                        <Button variant="outline" size="sm" asChild>
                          <Link
                            aria-label={`New version of ${pkg.name} in the app editor`}
                            to={`/organizations/${organizationId}/artifacts/stacks/new?${
                              Array.isArray(pkg.latest.spec?.services) ? "from" : "import"
                            }=${pkg.latest.id}`}
                          >
                            New version
                          </Link>
                        </Button>
                      ) : (
                        /* Image artifacts get new versions from registry pushes, not uploads. */
                        pkg.kind !== "systemd" &&
                        (pkg.latest.source ?? "file") === "file" && (
                          <Button
                            variant="outline"
                            size="sm"
                            aria-label={`Upload new version of ${pkg.name}`}
                            onClick={() => onUploadVersion(pkg)}
                          >
                            <Upload className="mr-1.5 h-4 w-4" aria-hidden />
                            New version
                          </Button>
                        )
                      )}
                      {onDelete && (
                        <Button
                          variant="outline"
                          size="sm"
                          className="h-8 w-8 p-0 text-muted-foreground hover:border-flare hover:text-flare"
                          aria-label={`Delete ${pkg.name}`}
                          title="Delete this artifact and all its versions"
                          onClick={() => onDelete(pkg)}
                        >
                          <Trash2 className="h-4 w-4" aria-hidden />
                        </Button>
                      )}
                    </div>
                  </td>
                )}
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
