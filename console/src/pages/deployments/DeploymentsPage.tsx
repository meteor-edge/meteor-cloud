import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link, useLocation, useNavigate, useParams, useSearchParams } from "react-router-dom";

import {
  getArtifact,
  getDevice,
  listArtifactPackages,
  listDeployments,
  type Deployment,
} from "@/api/fleet";
import { getOrganization } from "@/api/organizations";
import { useAuth } from "@/auth/AuthContext";
import { DeploymentActions } from "@/components/deployments/DeploymentActions";
import { DeployProgress } from "@/components/deployments/DeployProgress";
import { DeployWizard } from "@/components/deployments/DeployWizard";
import { listRefetchInterval } from "@/components/deployments/liveStatus";
import { deployedArtifactLabel, deployedArtifactPath } from "@/components/deployments/deployLinks";
import { Button } from "@/components/ui/button";
import { LoadingRow } from "@/components/ui/loading";
import { RefreshButton } from "@/components/ui/refresh-button";
import { useRefreshAction } from "@/components/ui/use-refresh-action";
import { canManageDeployments, canRollbackDeployments } from "@/lib/permissions";

const PAGE_SIZE = 20;

const STATUS_LABELS: Record<string, string> = {
  in_progress: "In progress",
  completed: "Completed",
  cancelled: "Cancelled",
  failed: "Failed",
  paused: "Paused",
};

/** "from kidapp 2": what the Deploy replaced; on a rollback, the version it went back from. */
function PreviousVersions({
  deployment,
  organizationId,
}: {
  deployment: Deployment;
  organizationId: string;
}) {
  const previous = deployment.previous ?? [];
  if (previous.length === 0) {
    return null;
  }
  const [first, ...rest] = previous;
  return (
    <p className="mt-0.5 text-xs text-muted-foreground">
      from{" "}
      <Link
        to={`/organizations/${organizationId}/deployments/${first.deployment_id}`}
        className="hover:text-link hover:underline"
        title="The Deploy its devices ran before"
      >
        {first.name} {first.version}
      </Link>
      {rest.length > 0 && ` +${rest.length} more`}
    </p>
  );
}

export function DeploymentsPage() {
  const { organizationId = "" } = useParams();
  const { token } = useAuth();
  const navigate = useNavigate();
  // The page that sent the user here may say why, such as "Saved version 4".
  const notice: string | null = useLocation().state?.notice ?? null;
  const [searchParams, setSearchParams] = useSearchParams();
  const [page, setPage] = useState(1);
  const [showWizard, setShowWizard] = useState(searchParams.get("deploy") === "1");

  // `?artifact_id=` lists one artifact version's Deploys (from the Artifacts page); the wizard
  // also preselects it when opened with `deploy=1`.
  const initialArtifactId = searchParams.get("artifact_id");
  const deploying = searchParams.get("deploy") === "1";
  const artifactFilter = deploying ? "" : (initialArtifactId ?? "");
  const initialDeviceId = searchParams.get("device_id");
  // `?artifact=` lists every version of one artifact (its track of Deploys and rollbacks);
  // `?device_id=` without the wizard lists the Deploys that included that device.
  const artifactName = deploying ? "" : (searchParams.get("artifact") ?? "");
  const deviceFilter = deploying ? "" : (initialDeviceId ?? "");
  // `?from=` starts the wizard from an earlier Deploy ("Deploy again").
  const fromDeploymentId = deploying ? searchParams.get("from") : null;

  const orgQuery = useQuery({
    queryKey: ["organization", organizationId, token],
    queryFn: () => getOrganization(token!, organizationId),
    enabled: Boolean(token && organizationId),
  });

  const filterArtifactQuery = useQuery({
    queryKey: ["artifact", organizationId, artifactFilter, token],
    queryFn: () => getArtifact(token!, organizationId, artifactFilter),
    enabled: Boolean(token && organizationId && artifactFilter),
  });

  const packagesQuery = useQuery({
    queryKey: ["artifact-packages", organizationId, "deploy-filter", token],
    queryFn: () => listArtifactPackages(token!, organizationId, { page_size: 100 }),
    enabled: Boolean(token && organizationId),
  });
  const artifactNames = [
    ...new Set((packagesQuery.data?.items ?? []).map((item) => item.name)),
  ].sort((a, b) => a.localeCompare(b));

  const filterDeviceQuery = useQuery({
    queryKey: ["device", organizationId, deviceFilter, token],
    queryFn: () => getDevice(token!, organizationId, deviceFilter),
    enabled: Boolean(token && organizationId && deviceFilter),
  });

  const deploymentsQuery = useQuery({
    queryKey: [
      "deployments",
      organizationId,
      page,
      artifactFilter,
      artifactName,
      deviceFilter,
      token,
    ],
    queryFn: () =>
      listDeployments(token!, organizationId, {
        page,
        page_size: PAGE_SIZE,
        artifact_id: artifactFilter || undefined,
        artifact_name: artifactName || undefined,
        device_id: deviceFilter || undefined,
      }),
    enabled: Boolean(token && organizationId),
    // Same cadence as the detail page while a Deploy on this page is open; idle otherwise.
    refetchInterval: (query) => listRefetchInterval(query.state.data?.items),
  });

  const canManage = canManageDeployments(orgQuery.data?.current_user_role);
  const canRollback = canRollbackDeployments(orgQuery.data?.current_user_role);
  const total = deploymentsQuery.data?.total ?? 0;
  const totalPages = Math.max(1, Math.ceil(total / PAGE_SIZE));
  const items = deploymentsQuery.data?.items ?? [];
  const { refreshing, refresh } = useRefreshAction(() => deploymentsQuery.refetch());

  function openWizard() {
    setShowWizard(true);
  }

  function clearArtifactFilter() {
    setFilter("artifact_id", "");
  }

  function setFilter(key: "artifact" | "artifact_id" | "device_id", value: string) {
    setPage(1);
    const next = new URLSearchParams(searchParams);
    if (value) {
      next.set(key, value);
    } else {
      next.delete(key);
    }
    // A name filter replaces a one-version filter.
    if (key === "artifact") {
      next.delete("artifact_id");
    }
    setSearchParams(next, { replace: true });
  }

  function closeWizard() {
    setShowWizard(false);
    const next = new URLSearchParams(searchParams);
    next.delete("deploy");
    next.delete("artifact_id");
    next.delete("device_id");
    next.delete("from");
    setSearchParams(next, { replace: true });
  }

  return (
    <section className="mx-auto max-w-6xl space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="text-3xl font-semibold tracking-tight">Deployments</h1>
          <p className="mt-2 text-muted-foreground">
            History of Deploy actions: which artifact version went to which devices, and how far
            each device got.
          </p>
        </div>
        <div className="flex items-center gap-2">
          <RefreshButton
            label="Refresh deployments"
            spinning={refreshing}
            onClick={() => void refresh()}
          />
          {canManage && (
            <Button type="button" onClick={openWizard}>
              Deploy
            </Button>
          )}
        </div>
      </div>

      <div className="flex flex-wrap items-center gap-3 text-sm">
        <label className="flex items-center gap-2">
          <span className="text-muted-foreground">Artifact</span>
          <select
            aria-label="Filter by artifact"
            className="h-9 rounded-md border border-input bg-background px-2 text-sm"
            value={artifactName}
            onChange={(event) => setFilter("artifact", event.target.value)}
          >
            <option value="">All artifacts</option>
            {artifactName && !artifactNames.includes(artifactName) && (
              <option value={artifactName}>{artifactName}</option>
            )}
            {artifactNames.map((name) => (
              <option key={name} value={name}>
                {name}
              </option>
            ))}
          </select>
        </label>
        {deviceFilter && (
          <span className="flex items-center gap-2 rounded-full border border-border bg-muted/40 py-1 pl-3 pr-1">
            Device{" "}
            <Link
              to={`/organizations/${organizationId}/devices/${deviceFilter}`}
              className="font-medium text-link hover:underline"
            >
              {filterDeviceQuery.data?.name ?? "…"}
            </Link>
            <Button
              type="button"
              variant="ghost"
              size="sm"
              className="h-6 px-2"
              aria-label="Show Deploys of every device"
              onClick={() => setFilter("device_id", "")}
            >
              ×
            </Button>
          </span>
        )}
      </div>

      {artifactFilter && (
        <div className="flex flex-wrap items-center gap-3 rounded-md border border-border bg-muted/40 px-3 py-2 text-sm">
          <span>
            Deploys of{" "}
            <strong>
              {filterArtifactQuery.data
                ? `${filterArtifactQuery.data.name} ${filterArtifactQuery.data.version}`
                : filterArtifactQuery.isError
                  ? "(could not load this artifact version)"
                  : "…"}
            </strong>
          </span>
          <Button type="button" variant="outline" size="sm" onClick={clearArtifactFilter}>
            Show all Deploys
          </Button>
        </div>
      )}

      {deploymentsQuery.isError && (
        <p className="text-sm text-destructive">Could not load deployments.</p>
      )}

      <div className="overflow-x-auto rounded-md border border-border">
        <table className="w-full min-w-[880px] text-left text-sm">
          <thead className="border-b border-border bg-muted/40 text-muted-foreground">
            <tr>
              <th className="px-4 py-3 font-medium">Deploy</th>
              <th className="px-4 py-3 font-medium">Version</th>
              <th className="px-4 py-3 font-medium">Status</th>
              <th className="px-4 py-3 font-medium">Progress</th>
              <th className="px-4 py-3 font-medium">Created</th>
              <th className="px-4 py-3 font-medium">
                <span className="sr-only">Actions</span>
              </th>
            </tr>
          </thead>
          <tbody>
            {items.map((deployment) => {
              const artifactLabel = deployedArtifactLabel(deployment);
              const title = deployment.name || artifactLabel;
              return (
                <tr key={deployment.id} className="border-b border-border last:border-0">
                  <td className="px-4 py-3">
                    <Link
                      to={`/organizations/${organizationId}/deployments/${deployment.id}`}
                      className="font-medium text-link hover:underline"
                    >
                      {title}
                    </Link>
                  </td>
                  <td className="px-4 py-3">
                    {deployment.artifact ? (
                      <Link
                        to={deployedArtifactPath(organizationId, deployment.artifact)}
                        className="text-link hover:underline"
                      >
                        {artifactLabel}
                      </Link>
                    ) : (
                      <span className="text-muted-foreground">{artifactLabel}</span>
                    )}
                    <PreviousVersions deployment={deployment} organizationId={organizationId} />
                  </td>
                  <td className="px-4 py-3">
                    {STATUS_LABELS[deployment.status] ?? deployment.status}
                  </td>
                  <td className="px-4 py-3">
                    <DeployProgress counts={deployment.counts} />
                  </td>
                  <td className="px-4 py-3 text-muted-foreground">
                    {new Date(deployment.created_at).toLocaleString()}
                  </td>
                  <td className="px-4 py-3">
                    {token && (
                      <DeploymentActions
                        token={token}
                        organizationId={organizationId}
                        deployment={deployment}
                        canManage={canManage}
                        canRollback={canRollback}
                        compact
                        onRolledBack={(result) =>
                          void navigate(
                            `/organizations/${organizationId}/deployments/${result.deployments[0].id}`,
                          )
                        }
                      />
                    )}
                  </td>
                </tr>
              );
            })}
            {deploymentsQuery.isLoading && <LoadingRow colSpan={6} label="Loading deployments…" />}
            {!deploymentsQuery.isLoading && items.length === 0 && (
              <tr>
                <td colSpan={6} className="px-4 py-8 text-center text-muted-foreground">
                  {artifactFilter
                    ? "This version has not been deployed."
                    : artifactName || deviceFilter
                      ? "No Deploys match these filters."
                      : "No deployments yet."}
                  {canManage ? " Click Deploy to send an artifact version to devices." : ""}
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>

      {totalPages > 1 && (
        <div className="flex items-center gap-3">
          <Button
            type="button"
            variant="outline"
            size="sm"
            disabled={page <= 1}
            onClick={() => setPage((value) => value - 1)}
          >
            Previous
          </Button>
          <span className="text-sm text-muted-foreground">
            Page {page} of {totalPages}
          </span>
          <Button
            type="button"
            variant="outline"
            size="sm"
            disabled={page >= totalPages}
            onClick={() => setPage((value) => value + 1)}
          >
            Next
          </Button>
        </div>
      )}

      {showWizard && token && (
        <DeployWizard
          token={token}
          organizationId={organizationId}
          initialArtifactId={initialArtifactId}
          initialDeviceId={initialDeviceId}
          fromDeploymentId={fromDeploymentId}
          notice={notice}
          onClose={closeWizard}
          onCreated={(deploymentId) => {
            closeWizard();
            void navigate(`/organizations/${organizationId}/deployments/${deploymentId}`);
          }}
        />
      )}
    </section>
  );
}
