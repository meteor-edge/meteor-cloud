import { useEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";

import {
  deleteArtifactAllVersions,
  listArtifactPackages,
  listDeviceTypes,
  type Artifact,
  type ArtifactKind,
  type ArtifactPackage,
  type ArtifactPackageListParams,
} from "@/api/fleet";
import { ApiError } from "@/api/http";
import { getOrganization } from "@/api/organizations";
import { useAuth } from "@/auth/AuthContext";
import { ArtifactPackageTable } from "@/components/artifacts/ArtifactPackageTable";
import { ArtifactUploadDialog } from "@/components/artifacts/ArtifactUploadDialog";
import { KairosOsUpdateDialog } from "@/components/artifacts/KairosOsUpdateDialog";
import {
  ARTIFACT_KIND_SECTION_LABELS,
  UPLOAD_KINDS,
  ARTIFACT_KINDS,
  artifactVersionsPath,
} from "@/components/artifacts/artifactTypes";
import { useArtifactActions } from "@/components/artifacts/useArtifactActions";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Loading } from "@/components/ui/loading";
import { Tabs } from "@/components/ui/tabs";
import { canManageArtifacts, canManageDeployments, canPublishOsImages } from "@/lib/permissions";

const PAGE_SIZE = 20;

type TypeTab = ArtifactKind | "all";

const TYPE_TABS: { id: TypeTab; label: string }[] = [
  { id: "all", label: "All artifacts" },
  ...ARTIFACT_KINDS.map((value) => ({ id: value, label: ARTIFACT_KIND_SECTION_LABELS[value] })),
];

function parseType(value: string | null): ArtifactKind | undefined {
  return ARTIFACT_KINDS.find((item) => item === value);
}
const SELECT_CLASS = "h-10 rounded-md border border-input bg-field text-foreground px-3 text-sm";

export function ArtifactsPage() {
  const { organizationId = "" } = useParams();
  const { token } = useAuth();
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  // "type" is the name from before artifact kinds; old bookmarks keep their filter.
  const type = parseType(searchParams.get("kind") ?? searchParams.get("type"));
  const [deviceTypeId, setDeviceTypeId] = useState("");
  const [search, setSearch] = useState(searchParams.get("search") ?? "");
  const [page, setPage] = useState(1);
  // null: closed; "new": a new artifact; an artifact: the next version of it.
  const [upload, setUpload] = useState<"new" | Artifact | null>(null);
  const [kairos, setKairos] = useState(false);
  const [error, setError] = useState<string | null>(null);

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

  const params: ArtifactPackageListParams = {
    kind: type,
    device_type_id: deviceTypeId || undefined,
    search: search || undefined,
    page,
    page_size: PAGE_SIZE,
  };
  const packagesQuery = useQuery({
    queryKey: ["artifacts", organizationId, "packages", params, token],
    queryFn: () => listArtifactPackages(token!, organizationId, params),
    enabled: Boolean(token && organizationId),
  });

  const canManage = canManageArtifacts(orgQuery.data?.current_user_role);
  const canPublish = canPublishOsImages(orgQuery.data?.current_user_role);
  const canDeploy = canManageDeployments(orgQuery.data?.current_user_role);
  const { refresh } = useArtifactActions(token, organizationId, setError);

  async function onDeletePackage(pkg: ArtifactPackage) {
    // Every version goes, also those a device type filter hides.
    const count = pkg.all_version_count || pkg.version_count;
    const versions = count === 1 ? "its version" : `all ${count} versions`;
    const registry =
      pkg.latest.source === "registry_image"
        ? " The images stay in the registry; a new push makes the artifact again."
        : "";
    if (!window.confirm(`Delete ${pkg.name} and ${versions}? This cannot be undone.${registry}`)) {
      return;
    }
    setError(null);
    try {
      await deleteArtifactAllVersions(token!, organizationId, pkg.latest.id, count);
      await refresh();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not delete the artifact.");
    }
  }

  const total = packagesQuery.data?.total ?? 0;
  const totalPages = Math.max(1, Math.ceil(total / PAGE_SIZE));
  // A delete can empty the last page: go to the new last one.
  const loaded = packagesQuery.data !== undefined;
  useEffect(() => {
    if (loaded && page > totalPages) setPage(totalPages);
  }, [loaded, page, totalPages]);

  function updateFilter(apply: () => void) {
    setPage(1);
    apply();
  }

  function onTypeChange(next: TypeTab) {
    updateFilter(() => setSearchParams(next === "all" ? {} : { kind: next }));
  }

  return (
    <section className="mx-auto max-w-6xl space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="text-3xl font-semibold tracking-tight">Artifacts</h1>
          <p className="mt-2 text-muted-foreground">
            What you install on devices: apps (one or several containers), systemd units, OS updates
            and OS images. Each artifact keeps all its versions; all but OS images can be deployed
            (OS images are flashed).
          </p>
        </div>
        {/* Apps start from New app; the other kinds are uploaded on their own tab. */}
        <div className="flex flex-wrap gap-2">
          {type === "docker" && (
            <Button variant="secondary" asChild>
              <Link to={`/organizations/${organizationId}/images`}>Registry images</Link>
            </Button>
          )}
          {canManage && (!type || type === "docker" || type === "docker_compose") && (
            <Button asChild>
              <Link to={`/organizations/${organizationId}/artifacts/new`}>New app</Link>
            </Button>
          )}
          {canManage && (type === "systemd" || type === "os_image") && (
            <Button onClick={() => setUpload("new")}>
              {type === "os_image" ? "Upload OS image" : "Upload systemd unit"}
            </Button>
          )}
          {canManage && type === "os_update" && (
            <>
              <Button variant="secondary" onClick={() => setKairos(true)}>
                From registry image (Kairos)
              </Button>
              <Button onClick={() => setUpload("new")}>Upload .mender</Button>
            </>
          )}
        </div>
      </div>

      <Tabs tabs={TYPE_TABS} active={type ?? "all"} onChange={onTypeChange} label="Artifact kind" />
      {type === "os_update" && (
        <p className="text-sm text-muted-foreground">
          A/B updates of the whole OS: a Mender <code>.mender</code> file, or a Kairos image from
          the registry. Deploy one to A/B devices; each reboots into the new OS and goes back by
          itself if it does not come up. Images to flash a card belong under OS images.
        </p>
      )}
      {type === "os_image" && (
        <p className="text-sm text-muted-foreground">
          Disk images to flash a card with Meteor Imager. They are not deployed; to update the OS of
          running devices, use OS updates.
        </p>
      )}
      {type === "docker" && (
        <p className="text-sm text-muted-foreground">
          Each push to the registry makes a version (<code>docker push</code>, see Registry images).
          OS images are flashed with Meteor Imager or updated over the air, not deployed.
        </p>
      )}

      <div className="grid gap-3 rounded-lg border border-border bg-card p-4 shadow-glow md:grid-cols-2">
        <Input
          aria-label="Search artifacts"
          placeholder="Search name…"
          value={search}
          onChange={(event) => updateFilter(() => setSearch(event.target.value))}
        />
        <select
          aria-label="Filter by device type"
          className={SELECT_CLASS}
          value={deviceTypeId}
          onChange={(event) => updateFilter(() => setDeviceTypeId(event.target.value))}
        >
          <option value="">All device types</option>
          {(typesQuery.data ?? []).map((item) => (
            <option key={item.id} value={item.id}>
              {item.name}
            </option>
          ))}
        </select>
      </div>

      {error && (
        <p className="rounded-md bg-ember px-2 py-1 text-sm font-medium text-midnight">{error}</p>
      )}

      <ArtifactPackageTable
        organizationId={organizationId}
        packages={packagesQuery.data?.items ?? []}
        canManage={canManage}
        canDeploy={canDeploy}
        showKind={!type}
        onUploadVersion={(pkg) => setUpload(pkg.latest)}
        onDelete={canManage ? onDeletePackage : undefined}
        emptyMessage={
          packagesQuery.isLoading ? (
            <Loading label="Loading artifacts…" className="py-4" />
          ) : packagesQuery.isError ? (
            `Could not load artifacts: ${
              packagesQuery.error instanceof ApiError
                ? packagesQuery.error.message
                : "try again later."
            }`
          ) : (
            "No artifacts found."
          )
        }
      />

      <div className="flex items-center justify-between gap-3">
        <p className="text-sm text-muted-foreground">{total} artifact(s)</p>
        <div className="flex items-center gap-2">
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
      </div>

      {kairos && token && (
        <KairosOsUpdateDialog
          token={token}
          organizationId={organizationId}
          onClose={() => setKairos(false)}
          onCreated={async (artifact) => {
            setKairos(false);
            await refresh();
            navigate(
              artifactVersionsPath(organizationId, { kind: artifact.kind, name: artifact.name }),
            );
          }}
        />
      )}

      {upload && token && (
        <ArtifactUploadDialog
          token={token}
          organizationId={organizationId}
          deviceTypes={typesQuery.data ?? []}
          defaultType={type && UPLOAD_KINDS.includes(type) ? type : "systemd"}
          canPublish={canPublish}
          basedOn={upload === "new" ? undefined : upload}
          onClose={() => setUpload(null)}
          onUploaded={async (artifact) => {
            setUpload(null);
            await refresh();
            navigate(
              artifactVersionsPath(organizationId, { kind: artifact.kind, name: artifact.name }),
            );
          }}
        />
      )}
    </section>
  );
}
