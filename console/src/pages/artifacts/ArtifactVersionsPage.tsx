import { useEffect, useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Rocket } from "lucide-react";
import { Link, useLocation, useNavigate, useParams, useSearchParams } from "react-router-dom";

import {
  listArtifactPackages,
  listArtifacts,
  listDeviceTypes,
  type Artifact,
  type ArtifactKind,
} from "@/api/fleet";
import { getOrganization } from "@/api/organizations";
import { useAuth } from "@/auth/AuthContext";
import { isPlatformAdmin } from "@/auth/usePlatformAdmin";
import { AppPageCard } from "@/components/artifacts/AppPageCard";
import { ArtifactAccess } from "@/components/artifacts/ArtifactAccess";
import { ArtifactCleanupDialog } from "@/components/artifacts/ArtifactCleanupDialog";
import { ArtifactDeviceTypesDialog } from "@/components/artifacts/ArtifactDeviceTypesDialog";
import { ArtifactNewVersionDialog } from "@/components/artifacts/ArtifactNewVersionDialog";
import { ArtifactTable } from "@/components/artifacts/ArtifactTable";
import { ArtifactUploadDialog } from "@/components/artifacts/ArtifactUploadDialog";
import { ARTIFACT_KIND_LABELS, suggestNextVersion } from "@/components/artifacts/artifactTypes";
import { useArtifactActions } from "@/components/artifacts/useArtifactActions";
import {
  hubSlugOf,
  installPath,
  workloadKindForArtifactKind,
} from "@/components/deployments/deployLinks";
import { DeviceSetupDialog } from "@/components/fleet/DeviceSetupDialog";
import { ShowInHubCard } from "@/components/hub/ShowInHubCard";
import { StackUpdateOffers } from "@/components/stacks/StackUpdateOffers";
import { Button } from "@/components/ui/button";
import { Loading } from "@/components/ui/loading";
import {
  canManageApplications,
  canManageArtifacts,
  canManageDeployments,
  canManageEnrollmentKeys,
  canManageFleet,
  canPublishOsImages,
} from "@/lib/permissions";

const PAGE_SIZE = 50;
/** Kinds with a README and settings of their own. */
const APP_KINDS: readonly ArtifactKind[] = ["docker", "docker_compose"];

/** Every version of one artifact (kind + name), newest first, with where each one runs. */
export function ArtifactVersionsPage() {
  const { organizationId = "", kind: kindParam = "", name = "" } = useParams();
  const kind = Object.hasOwn(ARTIFACT_KIND_LABELS, kindParam)
    ? (kindParam as ArtifactKind)
    : undefined;
  const { token } = useAuth();
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  const version = searchParams.get("version") ?? "";
  const [page, setPage] = useState(1);
  const [showUpload, setShowUpload] = useState(false);
  const [newVersionFrom, setNewVersionFrom] = useState<Artifact | null>(null);
  const [editTypesOf, setEditTypesOf] = useState<Artifact | null>(null);
  const [setupImage, setSetupImage] = useState<Artifact | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [cleanup, setCleanup] = useState(false);
  // The form that saved a version may have something to say about it.
  const [notice, setNotice] = useState<string | null>(useLocation().state?.notice ?? null);

  const orgQuery = useQuery({
    queryKey: ["organization", organizationId, token],
    queryFn: () => getOrganization(token!, organizationId),
    enabled: Boolean(token && organizationId),
  });
  const typesQuery = useQuery({
    queryKey: ["device-types", organizationId, token],
    queryFn: () => listDeviceTypes(token!, organizationId),
    enabled: Boolean(token && organizationId),
  });
  // A selected version (a link from a Deploy) is an exact match: "1.0" must not also show "1.0.1".
  const params = {
    kind,
    name,
    version: version || undefined,
    version_exact: version ? true : undefined,
    page,
    page_size: PAGE_SIZE,
  };
  const versionsQuery = useQuery({
    queryKey: ["artifacts", organizationId, "versions", params, token],
    queryFn: () => listArtifacts(token!, organizationId, params),
    enabled: Boolean(token && organizationId && kind && name),
  });
  // The newest version overall, also when the list is filtered to one version.
  const latestQuery = useQuery({
    queryKey: ["artifacts", organizationId, "latest", kind, name, token],
    queryFn: () => listArtifacts(token!, organizationId, { kind, name, page: 1, page_size: 1 }),
    enabled: Boolean(token && organizationId && kind && name),
  });

  // Devices running any version, not only the versions on this page.
  const packageQuery = useQuery({
    queryKey: ["artifacts", organizationId, "package", kind, name, token],
    queryFn: () =>
      listArtifactPackages(token!, organizationId, { kind, name, page: 1, page_size: 1 }),
    enabled: Boolean(token && organizationId && kind && name),
  });

  const canManage = canManageArtifacts(orgQuery.data?.current_user_role);
  const canDeploy = canManageDeployments(orgQuery.data?.current_user_role);
  const canPublish = canPublishOsImages(orgQuery.data?.current_user_role);
  const canSetUpDevices = canManageFleet(orgQuery.data?.current_user_role);
  const { onDownload, onDelete, onTogglePublished, refresh } = useArtifactActions(
    token,
    organizationId,
    setError,
  );
  const deviceTypeNames = useMemo(
    () => new Map((typesQuery.data ?? []).map((item) => [item.id, item.name])),
    [typesQuery.data],
  );

  const versions = versionsQuery.data?.items ?? [];
  const latest = latestQuery.data?.items[0];
  const shown = version ? versions[0] : latest;
  const totalVersions = latestQuery.data?.total ?? 0;
  const runningOn = packageQuery.data?.items[0]?.device_count ?? 0;
  const total = versionsQuery.data?.total ?? 0;
  const totalPages = Math.max(1, Math.ceil(total / PAGE_SIZE));
  // Deleting the last row of the last page leaves a page past the end: go back to the last one.
  const lastPage = versionsQuery.isSuccess ? totalPages : null;
  useEffect(() => {
    if (lastPage !== null && page > lastPage) setPage(lastPage);
  }, [lastPage, page]);
  const isImage = (latest?.source ?? "file") !== "file";
  // Stacks are edited in the stack builder, which writes a new Compose file.
  const isStack = Array.isArray(latest?.spec?.services);
  const displayName = latest?.name ?? name;

  if (!kind) {
    return (
      <section className="mx-auto max-w-6xl space-y-4">
        <p className="text-muted-foreground">Unknown artifact kind “{kindParam}”.</p>
        <Link to={`/organizations/${organizationId}/artifacts`} className="text-link">
          Back to artifacts
        </Link>
      </section>
    );
  }

  return (
    <section className="mx-auto max-w-6xl space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <p className="text-sm text-muted-foreground">
            <Link to={`/organizations/${organizationId}/artifacts`} className="text-link">
              Artifacts
            </Link>{" "}
            ›{" "}
            <Link
              to={`/organizations/${organizationId}/artifacts?kind=${kind}`}
              className="text-link"
            >
              {ARTIFACT_KIND_LABELS[kind]}
            </Link>
          </p>
          <h1 className="mt-1 text-3xl font-semibold tracking-tight">{displayName}</h1>
          <p className="mt-2 text-muted-foreground">
            {totalVersions} version{totalVersions === 1 ? "" : "s"}
            {latest && (
              <>
                {" "}
                · latest <span className="font-mono">{latest.version}</span>
              </>
            )}
            {!version && runningOn > 0 && (
              <>
                {" "}
                · installed on {runningOn} device{runningOn === 1 ? "" : "s"}
              </>
            )}
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          {canDeploy && latest && workloadKindForArtifactKind(kind) && (
            <Button asChild>
              <Link to={installPath(organizationId, latest)}>
                <Rocket className="mr-1.5 h-4 w-4" aria-hidden />
                {hubSlugOf(latest)
                  ? "Open in MeteorHub"
                  : `${kind === "os_update" ? "Deploy OS update" : "Deploy"} ${latest.version}`}
              </Link>
            </Button>
          )}
          {canManage && latest && (
            <>
              {totalVersions > 1 && (
                <Button variant="outline" onClick={() => setCleanup(true)}>
                  Clean up old versions
                </Button>
              )}
              {isStack ? (
                <Button asChild>
                  <Link
                    to={`/organizations/${organizationId}/artifacts/stacks/new?from=${latest.id}`}
                  >
                    Edit app (new version)
                  </Link>
                </Button>
              ) : latest.kind === "docker_compose" ? (
                // Uploaded before stacks: it keeps deploying; a new version is made as a stack.
                <Button asChild>
                  <Link
                    to={`/organizations/${organizationId}/artifacts/stacks/new?import=${latest.id}`}
                  >
                    Open in app editor
                  </Link>
                </Button>
              ) : isImage ? (
                <>
                  <Button variant="secondary" onClick={() => setNewVersionFrom(latest)}>
                    New version with changed settings
                  </Button>
                  {latest.kind === "docker" && (
                    <Button variant="secondary" asChild>
                      <Link
                        to={`/organizations/${organizationId}/artifacts/stacks/new?container=${latest.id}`}
                      >
                        Add a container or file
                      </Link>
                    </Button>
                  )}
                </>
              ) : (
                kind !== "systemd" && (
                  <Button onClick={() => setShowUpload(true)}>Upload new version</Button>
                )
              )}
            </>
          )}
        </div>
      </div>

      {version && (
        <div className="flex items-center gap-3 rounded-md border border-border bg-card px-4 py-2 text-sm">
          <span>
            Showing version <span className="font-mono">{version}</span>
          </span>
          <Button variant="ghost" size="sm" onClick={() => setSearchParams({})}>
            Show all versions
          </Button>
        </div>
      )}

      {shown && token && APP_KINDS.includes(kind) && (
        <AppPageCard
          // Another version has its own page: an open editor does not move to it.
          key={shown.id}
          token={token}
          organizationId={organizationId}
          artifact={shown}
          canManage={canManage}
        />
      )}

      {shown && token && APP_KINDS.includes(kind) && isPlatformAdmin(token) && (
        <ShowInHubCard key={`hub-${shown.id}`} token={token} artifact={shown} />
      )}

      {isStack && latest && token && !version && (
        <StackUpdateOffers
          token={token}
          organizationId={organizationId}
          latest={latest}
          canManage={canManage}
          onSaved={async (saved) => {
            await refresh();
            // Straight on to deploying it: saving alone changes no device.
            if (canDeploy && !hubSlugOf(saved)) {
              void navigate(installPath(organizationId, saved), {
                state: {
                  notice: `Saved version ${saved.version} of ${saved.name} with the new images. Deploy it to update devices.`,
                },
              });
              return;
            }
            setNotice(
              `Saved version ${saved.version} with the new images. Deploy it to update devices.`,
            );
          }}
        />
      )}

      {notice && <p className="rounded-md border border-border px-3 py-2 text-sm">{notice}</p>}

      {error && (
        <p className="rounded-md bg-ember px-2 py-1 text-sm font-medium text-midnight">{error}</p>
      )}

      {latest && token && !version && (
        <ArtifactAccess
          token={token}
          organizationId={organizationId}
          artifactId={latest.id}
          canManage={canManageApplications(orgQuery.data?.current_user_role)}
        />
      )}

      <ArtifactTable
        artifacts={versions}
        canManage={canManage}
        canDeploy={canDeploy}
        latestId={latest?.id}
        showDevices
        onNewVersion={setNewVersionFrom}
        onDownload={(artifact) =>
          artifact.kind === "os_image" && canSetUpDevices
            ? setSetupImage(artifact)
            : onDownload(artifact)
        }
        onDelete={onDelete}
        onTogglePublished={kind === "os_image" ? onTogglePublished : undefined}
        canPublish={canPublish}
        deviceTypeNames={deviceTypeNames}
        onEditDeviceTypes={setEditTypesOf}
        organizationId={organizationId}
        emptyMessage={
          versionsQuery.isLoading ? (
            <Loading label="Loading versions…" className="py-4" />
          ) : versionsQuery.isError ? (
            "Could not load the versions. Reload the page to try again."
          ) : (
            "No versions found."
          )
        }
      />

      {totalPages > 1 && (
        <div className="flex items-center justify-end gap-2">
          <Button
            variant="secondary"
            size="sm"
            disabled={page <= 1}
            onClick={() => setPage((current) => Math.max(1, current - 1))}
          >
            Previous
          </Button>
          <span className="text-sm text-muted-foreground">
            Page {page} of {totalPages}
          </span>
          <Button
            variant="secondary"
            size="sm"
            disabled={page >= totalPages}
            onClick={() => setPage((current) => Math.min(totalPages, current + 1))}
          >
            Next
          </Button>
        </div>
      )}

      {showUpload && token && latest && (
        <ArtifactUploadDialog
          token={token}
          organizationId={organizationId}
          deviceTypes={typesQuery.data ?? []}
          canPublish={canPublish}
          basedOn={latest}
          onClose={() => setShowUpload(false)}
          onUploaded={async () => {
            setShowUpload(false);
            setSearchParams({});
            await refresh();
          }}
        />
      )}

      {newVersionFrom && token && (
        <ArtifactNewVersionDialog
          token={token}
          organizationId={organizationId}
          source={newVersionFrom}
          // Suggest a number after the newest version, not after an old one being copied.
          suggestedVersion={suggestNextVersion(latest?.version ?? newVersionFrom.version)}
          onClose={() => setNewVersionFrom(null)}
          onCreated={async (_, hubNotice) => {
            setNewVersionFrom(null);
            setNotice(hubNotice);
            setSearchParams({});
            await refresh();
          }}
        />
      )}

      {setupImage && token && (
        <DeviceSetupDialog
          token={token}
          organizationId={organizationId}
          canCreateKey={canManageEnrollmentKeys(orgQuery.data?.current_user_role)}
          image={setupImage}
          onDownloadImage={onDownload}
          onClose={() => setSetupImage(null)}
        />
      )}

      {editTypesOf && token && (
        <ArtifactDeviceTypesDialog
          token={token}
          organizationId={organizationId}
          artifact={editTypesOf}
          deviceTypes={typesQuery.data ?? []}
          onClose={() => setEditTypesOf(null)}
          onSaved={async () => {
            setEditTypesOf(null);
            await refresh();
          }}
        />
      )}
      {cleanup && latest && token && (
        <ArtifactCleanupDialog
          token={token}
          organizationId={organizationId}
          artifact={latest}
          onClose={() => setCleanup(false)}
          onDone={(deleted) => {
            setCleanup(false);
            setNotice(`Deleted ${deleted} old version${deleted === 1 ? "" : "s"}.`);
            void refresh();
          }}
        />
      )}
    </section>
  );
}
