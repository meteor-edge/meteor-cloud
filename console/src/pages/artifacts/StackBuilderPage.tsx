import { useEffect, useMemo, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";

import {
  downloadArtifactText,
  getAppPage,
  getArtifact,
  getStackFiles,
  importStackArchive,
  listArtifacts,
  listDeviceTypes,
  previewStack,
  saveStack,
  type AppPage,
  type StackImportResult,
  type StackSavePayload,
  type StackWarning,
} from "@/api/fleet";
import { ApiError } from "@/api/http";
import { getOrganization } from "@/api/organizations";
import { useAuth } from "@/auth/AuthContext";
import { DeviceTypeChecklist } from "@/components/artifacts/DeviceTypeChecklist";
import { ImageChecks, useImageChecks, volumeNameFor } from "@/components/artifacts/ImageChecks";
import {
  artifactVersionsPath,
  nextFreeVersion,
  versionTaken,
} from "@/components/artifacts/artifactTypes";
import { hubSlugOf, installPath } from "@/components/deployments/deployLinks";
import { useKeepInHub } from "@/components/hub/useKeepInHub";
import { StackFilesEditor } from "@/components/stacks/StackFilesEditor";
import { StackServiceForm } from "@/components/stacks/StackServiceForm";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Loading } from "@/components/ui/loading";
import { Tabs } from "@/components/ui/tabs";
import { containerToStack } from "@/lib/containerToStack";
import { folderArchive, isWholeApp, sizeProblem, type FolderFile } from "@/lib/folderUpload";
import { canManageDeployments } from "@/lib/permissions";
import { saveFile } from "@/lib/saveFile";
import {
  composeToStack,
  moveToSecret,
  SECRET_ENV_NAME,
  secretCandidates,
  stackToCompose,
  unknownServiceReferences,
  type StackPage,
  type StackService,
} from "@/lib/stackCompose";
import {
  bundleChoices,
  bundlePathProblem,
  checkBundle,
  filesFromImport,
  filesFromVersion,
  filesPayload,
  readLocalFile,
  type BundleFile,
} from "@/lib/stackFiles";
import { keptStackSettings } from "@/lib/stackUpdates";

type Tab = "form" | "yaml" | "files";

/** What the editor holds: its services, and the file's x-meteorcloud part if it has one. */
type Stack = { services: StackService[]; page: StackPage | null };

const NEW_SERVICE: StackService = { name: "", image: "" };

function nextServiceName(services: StackService[]): string {
  const names = new Set(services.map((service) => service.name));
  let index = services.length + 1;
  while (names.has(`service-${index}`)) index += 1;
  return `service-${index}`;
}

/** Services from a saved stack spec, without the digests the server pinned (it pins again on save). */
function servicesFromSpec(spec: Record<string, unknown> | null | undefined): StackService[] {
  const services = (spec?.services as StackService[] | undefined) ?? [];
  return services.map((service) => {
    const copy = { ...service };
    delete copy.image_digest;
    return copy;
  });
}

export function StackBuilderPage() {
  const { organizationId = "" } = useParams();
  const [searchParams] = useSearchParams();
  // from: a stack's version to edit; import: a Compose file uploaded before stacks;
  // container: an app of one container that gets more containers or files.
  const containerId = searchParams.get("container");
  const importId = searchParams.get("import");
  const fromId = searchParams.get("from") ?? importId;
  const { token } = useAuth();
  const navigate = useNavigate();
  const queryClient = useQueryClient();

  // A new app opens on Files, the first tab, or where New app sent it; a new version on its Form.
  const [tab, setTab] = useState<Tab>(
    searchParams.get("start") === "yaml" ? "yaml" : fromId || containerId ? "form" : "files",
  );
  const [name, setName] = useState("");
  // null: the suggested next version (the newest number plus one), until the user types one.
  const [typedVersion, setVersion] = useState<string | null>(null);
  // Kept from the source version: the devices' workload stays the same one.
  const [projectName, setProjectName] = useState<string | undefined>(undefined);
  // Settings the builder does not edit, kept from the source version: stack env, health check, MeteorCloud.
  const [kept, setKept] = useState<Pick<StackSavePayload, "env" | "health_check" | "meteorcloud">>(
    {},
  );
  const [description, setDescription] = useState("");
  const [deviceTypeIds, setDeviceTypeIds] = useState<string[]>([]);
  const [secretEnv, setSecretEnv] = useState<string[]>([]);
  const [newSecret, setNewSecret] = useState("");
  const [services, setServicesState] = useState<StackService[]>([{ ...NEW_SERVICE, name: "app" }]);
  const [yamlText, setYamlText] = useState(() => stackToCompose([{ ...NEW_SERVICE, name: "app" }]));
  // The file's x-meteorcloud part. Null: the stack keeps the settings of its newest version.
  const [page, setPage] = useState<StackPage | null>(null);
  // README, icon and summary of the app of one container this one is made from.
  const [carried, setCarried] = useState<Partial<AppPage>>({});
  // The container with the saved stack's web page, once one was renamed. Its place counts while
  // another one has the same name, as happens while a name is typed.
  const [webAt, setWebAt] = useState<{ name: string; index: number } | null>(null);
  // The image of that app stays the build it is, until another image is typed.
  const [pinned, setPinned] = useState<{ image: string; digest: string } | null>(null);
  const [yamlError, setYamlError] = useState<string | null>(null);
  const [yamlWarnings, setYamlWarnings] = useState<string[]>([]);
  const [serverWarnings, setServerWarnings] = useState<StackWarning[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [checked, setChecked] = useState<string | null>(null);
  const [files, setFilesState] = useState<BundleFile[]>([]);
  // The files as they are now, for what was started earlier and reads for a while.
  const latestFiles = useRef(files);
  latestFiles.current = files;
  // .env files of an imported archive, offered as stack variables or secrets.
  const [envFiles, setEnvFiles] = useState<StackImportResult["env_files"]>([]);
  const [importing, setImporting] = useState(false);
  const archiveInput = useRef<HTMLInputElement>(null);
  const parseTimer = useRef<ReturnType<typeof setTimeout> | null>(null);

  const typesQuery = useQuery({
    queryKey: ["device-types", organizationId, token],
    queryFn: () => listDeviceTypes(token!, organizationId),
    enabled: Boolean(token && organizationId),
  });
  const imagesQuery = useQuery({
    queryKey: ["artifacts", organizationId, { source: "registry_image", page_size: 100 }, token],
    queryFn: () =>
      listArtifacts(token!, organizationId, { source: "registry_image", page_size: 100 }),
    enabled: Boolean(token && organizationId),
  });
  // The stack's versions so far: the next number is suggested from them and a duplicate is refused.
  const stackName = name.trim();
  const versionsQuery = useQuery({
    queryKey: ["artifacts", organizationId, { kind: "docker_compose", name: stackName }, token],
    queryFn: () =>
      listArtifacts(token!, organizationId, {
        kind: "docker_compose",
        name: stackName,
        page_size: 100,
      }),
    enabled: Boolean(token && organizationId && stackName),
  });
  const existingVersions = useMemo(
    () => (versionsQuery.data?.items ?? []).map((item) => item.version),
    [versionsQuery.data],
  );
  // After "4-2" that comes with MeteorCloud, "4-2-1": "4-3" is the next one it brings.
  const newest = versionsQuery.data?.items[0];
  const suggestedVersion = newest?.metadata?.hub_shipped
    ? `${newest.version}-1`
    : nextFreeVersion(existingVersions);
  const version = typedVersion ?? (stackName ? suggestedVersion : "");
  const versionProblem = !version.trim()
    ? stackName
      ? "Enter a version."
      : null
    : versionTaken(version, existingVersions)
      ? `${stackName} ${version.trim()} already exists. Choose another version.`
      : null;
  const fromQuery = useQuery({
    queryKey: ["artifact", organizationId, fromId, token],
    queryFn: () => getArtifact(token!, organizationId, fromId!),
    enabled: Boolean(token && organizationId && fromId),
  });

  /** Form edits: the YAML follows. */
  function setServices(next: StackService[], nextPage: StackPage | null = page) {
    setServicesState(next);
    setPage(nextPage);
    setYamlText(stackToCompose(next, nextPage));
    setYamlError(null);
    setYamlWarnings([]);
    setChecked(null);
  }

  const filesQuery = useQuery({
    queryKey: ["stack-files", organizationId, fromId, token],
    queryFn: () => getStackFiles(token!, organizationId, fromId!),
    enabled: Boolean(token && organizationId && fromId && !importId),
  });

  const savedPageQuery = useQuery({
    queryKey: ["app-page", organizationId, fromId, token],
    queryFn: () => getAppPage(token!, organizationId, fromId!),
    enabled: Boolean(token && organizationId && fromId && !importId),
  });

  // The source version's files fill the Files tab until the user changes them or imports.
  const filesTouched = useRef(false);
  useEffect(() => {
    if (filesQuery.data && !filesTouched.current) setFilesState(filesFromVersion(filesQuery.data));
  }, [filesQuery.data]);

  // Until they load, the Files tab cannot be edited: an edit would hide them from the new version.
  const filesLoading =
    Boolean(fromId) && !importId && !filesQuery.isSuccess && !filesTouched.current;

  function setFiles(next: BundleFile[]) {
    filesTouched.current = true;
    // A README.md or icon.svg among the files takes the place of the earlier one.
    const paths = next.map((file) => file.path);
    setCarried(({ readme, icon, ...rest }) => ({
      ...rest,
      ...(readme && !paths.includes("README.md") ? { readme } : {}),
      ...(icon && !paths.includes("icon.svg") ? { icon } : {}),
    }));
    setFilesState(next);
    setChecked(null);
  }

  /** An image is named: files without a compose.yaml join this app instead of replacing it. */
  const hasApp = services.some((service) => service.image.trim());

  async function addFiles(chosen: FolderFile[]) {
    if (chosen.some((item) => /(^|\/)\.env(\.|$)/.test(item.path)))
      throw new Error(
        "A .env file is not added: devices would hold its values in plain text. Put them under Secrets or in a container's Environment.",
      );
    const problem = chosen.map((item) => bundlePathProblem(item.path)).find(Boolean);
    const size = [
      ...latestFiles.current,
      ...chosen.map((item) => ({ size_bytes: item.file.size })),
    ].reduce((sum, item) => sum + item.size_bytes, 0);
    const refused = problem ?? sizeProblem(latestFiles.current.length + chosen.length, size);
    if (refused) throw new Error(refused);
    const added = await Promise.all(chosen.map((item) => readLocalFile(item.file, item.path)));
    const paths = new Set(added.map((file) => file.path));
    setFiles([...latestFiles.current.filter((file) => !paths.has(file.path)), ...added]);
  }

  /** A folder, or one zip: read as an archive, or why it is not an app. */
  async function onImportFiles(given: FolderFile[] | Promise<FolderFile[]>) {
    setError(null);
    setImporting(true);
    try {
      const chosen = await given;
      if (hasApp && !isWholeApp(chosen)) await addFiles(chosen);
      else await onImportArchive(await folderArchive(chosen));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not read the folder.");
    } finally {
      setImporting(false);
    }
  }

  /** A zip or tar.gz: its Compose file fills the form and YAML, its files the Files tab. */
  async function onImportArchive(file: File | undefined) {
    if (!token || !file) return;
    setError(null);
    setImporting(true);
    try {
      const result = await importStackArchive(token, organizationId, file);
      const parsed = composeToStack(result.compose);
      setServices(parsed.services, parsed.page ?? null);
      setWebAt(null);
      setYamlWarnings([...result.warnings, ...parsed.warnings]);
      setFiles(filesFromImport(result.files));
      setEnvFiles(result.env_files);
      if (!name.trim()) setName(file.name.replace(/\.(zip|tar\.gz|tgz)$/i, ""));
    } catch (err) {
      setError(
        err instanceof ApiError || err instanceof Error
          ? err.message
          : "Could not read the archive.",
      );
    } finally {
      setImporting(false);
      if (archiveInput.current) archiveInput.current.value = "";
    }
  }

  function applyEnvFile(index: number, as: "env" | "secrets" | "file" | "drop") {
    const entry = envFiles[index];
    if (as === "env")
      setKept((current) => ({ ...current, env: { ...current.env, ...entry.values } }));
    if (as === "secrets") {
      for (const key of Object.keys(entry.values)) addSecret(key);
    }
    if (as === "file") {
      const text = Object.entries(entry.values)
        .map(([key, value]) => `${key}=${value}`)
        .join("\n");
      setFiles([...files, { path: entry.path, size_bytes: text.length, text: `${text}\n` }]);
    }
    setEnvFiles(envFiles.filter((_, at) => at !== index));
  }

  const orgQuery = useQuery({
    queryKey: ["organization", organizationId, token],
    queryFn: () => getOrganization(token!, organizationId),
    enabled: Boolean(token && organizationId),
  });
  const canDeploy = canManageDeployments(orgQuery.data?.current_user_role);

  const containerQuery = useQuery({
    queryKey: ["container-app", organizationId, containerId, token],
    queryFn: async () => ({
      artifact: await getArtifact(token!, organizationId, containerId!),
      page: await getAppPage(token!, organizationId, containerId!),
    }),
    enabled: Boolean(token && organizationId && containerId),
    // Read once per visit: a refetch would undo what was changed here.
    staleTime: Infinity,
    gcTime: 0,
  });
  useEffect(() => {
    if (!containerQuery.data) return;
    const { artifact } = containerQuery.data;
    const made = containerToStack(artifact, containerQuery.data.page);
    setName(artifact.name);
    setDeviceTypeIds(artifact.device_type_ids ?? []);
    setDescription(artifact.description ?? "");
    setKept({ ...keptStackSettings(artifact.spec ?? {}), env: made.env });
    setSecretEnv(made.secretEnv);
    if (artifact.image_ref && artifact.image_digest)
      setPinned({ image: artifact.image_ref, digest: artifact.image_digest });
    const { summary, readme, icon, settings, web } = made.page;
    // Only what is there: an empty README would win over the README.md of a folder.
    setCarried({
      ...(summary ? { summary } : {}),
      ...(readme ? { readme } : {}),
      ...(icon ? { icon } : {}),
    });
    setServices([made.service], { settings, web });
  }, [containerQuery.data]);

  const importQuery = useQuery({
    queryKey: ["artifact-text", organizationId, importId, token],
    queryFn: () => downloadArtifactText(token!, organizationId, importId!),
    enabled: Boolean(token && organizationId && importId),
  });

  useEffect(() => {
    const source = fromQuery.data;
    if (!source) return;
    setName(source.name);
    setDeviceTypeIds(
      source.device_type_ids ?? (source.device_type_id ? [source.device_type_id] : []),
    );
    const project = source.spec?.project_name;
    setProjectName(typeof project === "string" ? project : undefined);
    const env = source.spec?.env;
    setKept({
      env:
        env && typeof env === "object" && !Array.isArray(env)
          ? (env as Record<string, string>)
          : undefined,
      ...keptStackSettings(source.spec ?? {}),
    });
    if (importId) return;
    const secrets = source.spec?.secret_env;
    setSecretEnv(Array.isArray(secrets) ? secrets.filter((item) => typeof item === "string") : []);
    const loaded = servicesFromSpec(source.spec);
    if (loaded.length) setServices(loaded);
  }, [fromQuery.data]);

  useEffect(() => {
    if (importQuery.data === undefined) return;
    try {
      const parsed = composeToStack(importQuery.data);
      setServices(parsed.services, parsed.page ?? null);
      setYamlWarnings(parsed.warnings);
    } catch {
      setError(
        "This stack is not a plain Compose file (a zip bundle?). It keeps deploying; build the stack from its images instead.",
      );
    }
  }, [importQuery.data]);

  useEffect(
    () => () => {
      if (parseTimer.current) clearTimeout(parseTimer.current);
    },
    [],
  );

  /** YAML edits and pastes: the form follows once the text parses. */
  function onYamlChange(text: string) {
    setYamlText(text);
    setChecked(null);
    if (parseTimer.current) clearTimeout(parseTimer.current);
    parseTimer.current = setTimeout(() => applyYaml(text), 300);
  }

  /** What the text holds (also put in the form), or null when it does not parse. */
  function applyYaml(text: string): Stack | null {
    try {
      const parsed = composeToStack(text);
      const stack = { services: parsed.services, page: parsed.page ?? null };
      setServicesState(stack.services);
      setPage(stack.page);
      setYamlWarnings(parsed.warnings);
      setYamlError(null);
      return stack;
    } catch (err) {
      setYamlError(err instanceof Error ? err.message : "Not a Compose file.");
      return null;
    }
  }

  /** The stack to send: on the YAML tab, the text as it is now (not a pending parse). */
  function currentStack(): Stack | null {
    if (tab !== "yaml") return { services, page };
    if (parseTimer.current) clearTimeout(parseTimer.current);
    return applyYaml(yamlText);
  }

  function selectTab(next: Tab) {
    // Leaving YAML that does not parse would save the services from before the edit.
    if (tab === "yaml" && next !== "yaml" && !currentStack()) return;
    setTab(next);
  }

  const imageOptions = useMemo(
    () =>
      [
        ...new Set((imagesQuery.data?.items ?? []).map((item) => item.image_ref).filter(Boolean)),
      ] as string[],
    [imagesQuery.data],
  );
  const checksQuery = useImageChecks(
    token,
    organizationId,
    services.map((service) => service.image),
    deviceTypeIds,
  );
  const hints = useMemo(() => unknownServiceReferences(services), [services]);
  const bundle = useMemo(() => checkBundle(services, files), [services, files]);
  const choices = useMemo(() => bundleChoices(files), [files]);
  const candidates = useMemo(() => secretCandidates(services), [services]);

  function addSecret(secret: string) {
    setSecretEnv((current) => (current.includes(secret) ? current : [...current, secret].sort()));
    setChecked(null);
  }

  function payload(current: Stack): StackSavePayload {
    // Without its own settings in the file, a stack keeps its page; the server cannot know that
    // the container with the web page has another name now.
    const web = savedPageQuery.data?.web;
    const service = webAt?.name;
    const moved =
      !current.page &&
      web &&
      service &&
      service !== web.service &&
      current.services.some((item) => item.name === service)
        ? { web: { ...web, service } }
        : {};
    const given = { ...carried, ...moved, ...current.page };
    return {
      name: name.trim(),
      version: version.trim() || undefined,
      project_name: projectName,
      services: current.services.map((service) =>
        pinned && service.image === pinned.image
          ? { ...service, image_digest: pinned.digest }
          : service,
      ),
      ...(current.page || Object.keys(given).length ? { page: given } : {}),
      ...kept,
      secret_env: secretEnv,
      device_type_ids: deviceTypeIds,
      description: description.trim() || null,
      ...filesPayload(files, importId ? null : fromId),
    };
  }

  // What the editor holds now; a Check whose answer comes after a change is dropped.
  const editorState = useRef("");
  editorState.current = JSON.stringify([
    payload({ services, page }),
    tab === "yaml" ? yamlText : null,
  ]);

  async function onCheck() {
    if (!token) return;
    const current = currentStack();
    if (!current) return;
    setError(null);
    const sent = JSON.stringify([payload(current), tab === "yaml" ? yamlText : null]);
    try {
      const result = await previewStack(token, organizationId, payload(current));
      if (sent !== editorState.current) return;
      setServerWarnings(result.warnings);
      setChecked(result.compose);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not check the app.");
    }
  }

  // Installed with the form of MeteorHub, which only has the versions shown there.
  const fromHub = Boolean(newest && hubSlugOf(newest));
  const hub = useKeepInHub(token, versionsQuery.data?.items[0]?.id);

  async function onSave(deploy: boolean) {
    if (!token) return;
    if (versionProblem) {
      setError(versionProblem);
      return;
    }
    const current = currentStack();
    if (!current) return;
    setError(null);
    setSaving(true);
    try {
      const result = await saveStack(token, organizationId, payload(current));
      setServerWarnings(result.warnings);
      const notice = await hub.keep(result.artifact.id);
      await queryClient.invalidateQueries({ queryKey: ["artifacts", organizationId] });
      navigate(
        deploy && !notice
          ? installPath(organizationId, result.artifact, searchParams.get("device_id"))
          : artifactVersionsPath(organizationId, {
              kind: result.artifact.kind,
              name: result.artifact.name,
              version: result.artifact.version,
            }),
        { state: { notice } },
      );
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not save the app.");
    } finally {
      setSaving(false);
    }
  }

  // The tab's own text while typing; a payload built from it otherwise.
  const parsedForSave = tab === "yaml" ? !yamlError : true;
  const canSave =
    Boolean(name.trim()) &&
    services.length > 0 &&
    parsedForSave &&
    !saving &&
    !importing &&
    bundle.errors.length === 0 &&
    // A new version of a stack waits for its files, so none is dropped.
    (!fromId || Boolean(importId) || (filesQuery.isSuccess && savedPageQuery.isSuccess));

  // Nothing to edit before the container is there: it would replace what was typed.
  if (containerId && !containerQuery.data)
    return (
      <section className="mx-auto max-w-6xl space-y-6">
        {containerQuery.isError ? (
          <p role="alert" className="rounded-md border border-border px-3 py-2 text-sm">
            The app could not be loaded. Reload the page to try again.
          </p>
        ) : (
          <Loading label="Loading the app…" />
        )}
      </section>
    );

  return (
    <section className="mx-auto max-w-6xl space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <p className="text-sm text-muted-foreground">Artifacts</p>
          <h1 className="text-3xl font-semibold tracking-tight">
            {fromId ? `New version of ${fromQuery.data?.name ?? "app"}` : "New app"}
          </h1>
          <p className="mt-2 max-w-3xl text-muted-foreground">
            One or several containers that run together on a device. Drop a folder, fill in the
            form, or paste a Compose file. Containers reach each other by name.
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          <Button
            variant="secondary"
            disabled={importing || saving}
            onClick={() => archiveInput.current?.click()}
          >
            {importing ? "Reading…" : "Import .zip or .tar.gz"}
          </Button>
          <input
            ref={archiveInput}
            type="file"
            hidden
            accept=".zip,.tar.gz,.tgz,application/zip,application/gzip"
            aria-label="Stack archive"
            onChange={(event) => void onImportArchive(event.target.files?.[0])}
          />
          <Button variant="secondary" asChild>
            <Link to={`/organizations/${organizationId}/artifacts`}>Back to artifacts</Link>
          </Button>
        </div>
      </div>

      {containerId && (
        <p className="rounded-md border border-border px-3 py-2 text-sm">
          This makes a new, multi-container app. Uninstall the single container from a device before
          you deploy it there: both would open the same ports. Data in its volumes does not move
          along.
        </p>
      )}

      {envFiles.length > 0 && (
        <div
          aria-label="Environment files"
          className="space-y-2 rounded-lg border border-border bg-card p-4 text-sm"
        >
          {envFiles.map((entry, index) => (
            <div key={entry.path} className="flex flex-wrap items-center gap-2">
              <span>
                <code>{entry.path}</code> sets {Object.keys(entry.values).join(", ") || "nothing"}.
                Shipping it as a file would put these values on every device in plain text.
              </span>
              <Button size="sm" variant="secondary" onClick={() => applyEnvFile(index, "env")}>
                Use as stack variables
              </Button>
              <Button size="sm" variant="secondary" onClick={() => applyEnvFile(index, "secrets")}>
                Make them secrets
              </Button>
              <Button size="sm" variant="ghost" onClick={() => applyEnvFile(index, "file")}>
                Ship as a file
              </Button>
              <Button size="sm" variant="ghost" onClick={() => applyEnvFile(index, "drop")}>
                Leave out
              </Button>
            </div>
          ))}
        </div>
      )}

      <div className="grid gap-3 rounded-lg border border-border bg-card p-4 shadow-glow md:grid-cols-3">
        <div>
          <Label htmlFor="stack-name">Name</Label>
          <Input
            id="stack-name"
            value={name}
            disabled={Boolean(fromId)}
            placeholder="camera-stack"
            onChange={(event) => setName(event.target.value)}
          />
        </div>
        <div>
          <Label htmlFor="stack-version">Version</Label>
          <Input
            id="stack-version"
            value={version}
            placeholder="1"
            aria-invalid={Boolean(versionProblem)}
            onChange={(event) => setVersion(event.target.value)}
          />
          {versionProblem ? (
            <p role="alert" className="mt-1 text-xs text-destructive">
              {versionProblem}
            </p>
          ) : (
            existingVersions.length > 0 && (
              <p className="mt-1 text-xs text-muted-foreground">
                Newest: {existingVersions[0]}. Change the number if you like; each version is used
                once.
              </p>
            )
          )}
        </div>
        <div>
          <Label htmlFor="stack-description">Description</Label>
          <Input
            id="stack-description"
            value={description}
            onChange={(event) => setDescription(event.target.value)}
          />
        </div>
        {(typesQuery.data ?? []).length > 0 && (
          <div className="md:col-span-3">
            <DeviceTypeChecklist
              deviceTypes={typesQuery.data ?? []}
              selected={deviceTypeIds}
              onChange={setDeviceTypeIds}
            />
          </div>
        )}
      </div>

      <Tabs
        label="App editor"
        active={tab}
        onChange={selectTab}
        tabs={[
          { id: "files", label: "Files" },
          { id: "form", label: "Form" },
          { id: "yaml", label: "Compose YAML" },
        ]}
      />

      {tab === "files" && filesLoading && <Loading size="sm" label="Loading the app's files…" />}
      {tab === "files" && !filesLoading && (
        <StackFilesEditor
          files={files}
          compose={yamlText}
          check={bundle}
          importing={importing}
          canAdd={hasApp}
          onChange={setFiles}
          onImport={(chosen) => void onImportFiles(chosen)}
        />
      )}

      {tab === "form" && (
        <div className="space-y-4">
          {services.map((service, index) => (
            <StackServiceForm
              key={index}
              index={index}
              service={service}
              otherServices={services
                .filter((other, at) => at !== index && other.name)
                .map((other) => other.name)}
              imageOptions={imageOptions}
              fileChoices={choices}
              onChange={(next) => {
                const oldName = service.name && next.name !== service.name ? service.name : null;
                const webName = page?.web
                  ? page.web.service
                  : (webAt?.name ?? savedPageQuery.data?.web?.service);
                const named = services.flatMap((item, at) => (item.name === webName ? [at] : []));
                const webIndex = named.length === 1 ? named[0] : webAt?.index;
                const isWeb = webName != null && webIndex === index;
                if (webName != null && next.name !== service.name)
                  setWebAt({ name: isWeb ? next.name : webName, index: webIndex ?? -1 });
                setServices(
                  services.map((item, at) => {
                    if (at === index) return next;
                    if (!oldName || !item.depends_on?.[oldName]) return item;
                    // Keep "starts after" pointing at the renamed service.
                    const dependsOn = { ...item.depends_on, [next.name]: item.depends_on[oldName] };
                    delete dependsOn[oldName];
                    return { ...item, depends_on: dependsOn };
                  }),
                  page?.web && isWeb ? { ...page, web: { ...page.web, service: next.name } } : page,
                );
              }}
              onRemove={() =>
                setServices(
                  services
                    .filter((_, at) => at !== index)
                    .map((item) => {
                      if (!item.depends_on?.[service.name]) return item;
                      const dependsOn = { ...item.depends_on };
                      delete dependsOn[service.name];
                      return { ...item, depends_on: dependsOn };
                    }),
                  page?.web && page.web.service === service.name ? { ...page, web: null } : page,
                )
              }
            />
          ))}
          <Button
            type="button"
            variant="secondary"
            onClick={() =>
              setServices([...services, { ...NEW_SERVICE, name: nextServiceName(services) }])
            }
          >
            Add container
          </Button>
        </div>
      )}

      {tab === "yaml" && (
        <div className="space-y-2">
          <Label htmlFor="stack-yaml">Compose file</Label>
          <textarea
            id="stack-yaml"
            spellCheck={false}
            className="h-[28rem] w-full rounded-md border border-input bg-field p-3 font-mono text-sm"
            value={yamlText}
            onChange={(event) => onYamlChange(event.target.value)}
          />
          <p className="text-xs text-muted-foreground">
            Paste a Compose file or edit this one: the form follows. Images are pinned to digests
            when you save. Labels for the settings of the app go under <code>x-meteorcloud</code>.
          </p>
          {yamlError && (
            <p
              role="alert"
              className="rounded-md bg-ember px-2 py-1 text-sm font-medium text-midnight"
            >
              {yamlError}
            </p>
          )}
        </div>
      )}

      <ImageChecks
        checks={checksQuery.data}
        images={services.map((service) => ({
          label: service.name,
          image: service.image,
          mounted: [
            ...(service.volumes ?? []),
            ...(service.binds ?? []),
            ...(service.files ?? []),
          ].map((entry) => entry.split(":")[1] ?? ""),
        }))}
        onKeepFolder={(index, path) => {
          // On the YAML tab, the text as it is now: a pending parse is not lost.
          const current = currentStack();
          // By name: that text can have another container at this position.
          const { name: shown, image } = services[index];
          const found = current?.services.findIndex(
            (service) => service.name === shown && service.image === image,
          );
          if (!current || found === undefined || found < 0) return;
          const taken = current.services
            .flatMap((service) => service.volumes ?? [])
            .map((entry) => entry.split(":")[0]);
          const volume = `${volumeNameFor(path, taken)}:${path}`;
          setServices(
            current.services.map((service, at) =>
              at === found
                ? { ...service, volumes: [...(service.volumes ?? []), volume] }
                : service,
            ),
            current.page,
          );
        }}
      />

      <div
        aria-label="Stack secrets"
        className="space-y-3 rounded-lg border border-border bg-card p-4 shadow-glow"
      >
        <div>
          <h2 className="font-medium">Secrets</h2>
          <p className="text-sm text-muted-foreground">
            Values that are not stored in the app. Containers read them as <code>{"${NAME}"}</code>;
            each deploy asks for them and keeps them encrypted.
          </p>
        </div>
        {secretEnv.length > 0 && (
          <ul className="flex flex-wrap gap-2">
            {secretEnv.map((secret) => (
              <li
                key={secret}
                className="flex items-center gap-1 rounded-md border border-border px-2 py-0.5 font-mono text-xs"
              >
                {secret}
                <button
                  type="button"
                  aria-label={`Remove secret ${secret}`}
                  className="text-muted-foreground hover:text-foreground"
                  onClick={() => setSecretEnv(secretEnv.filter((item) => item !== secret))}
                >
                  ×
                </button>
              </li>
            ))}
          </ul>
        )}
        {candidates.length > 0 && (
          <ul className="space-y-1 text-sm">
            {candidates.map((candidate) => (
              <li
                key={`${candidate.service}/${candidate.name}`}
                className="flex items-center gap-2"
              >
                <span>
                  {candidate.service}: {candidate.name} is written in plain text.
                </span>
                <Button
                  type="button"
                  size="sm"
                  variant="secondary"
                  onClick={() => {
                    // On the YAML tab, the text as it is now: a pending parse is not lost.
                    const current = currentStack();
                    if (!current) return;
                    const moved = moveToSecret(current.services, candidate);
                    setServices(moved.services, current.page);
                    addSecret(moved.secret);
                  }}
                >
                  Move {candidate.name} to secret
                </Button>
              </li>
            ))}
          </ul>
        )}
        <form
          className="flex gap-2"
          onSubmit={(event) => {
            event.preventDefault();
            const secret = newSecret.trim();
            if (!SECRET_ENV_NAME.test(secret)) return;
            addSecret(secret);
            setNewSecret("");
          }}
        >
          <Input
            aria-label="New secret name"
            className="max-w-xs font-mono"
            placeholder="DB_PASSWORD"
            value={newSecret}
            onChange={(event) => setNewSecret(event.target.value)}
          />
          <Button
            type="submit"
            variant="secondary"
            disabled={!SECRET_ENV_NAME.test(newSecret.trim())}
          >
            Add secret
          </Button>
        </form>
      </div>

      {/* The Files tab lists them itself, next to the files. */}
      {bundle.errors.length > 0 && tab !== "files" && (
        <ul
          aria-label="Stack file problems"
          className="space-y-1 rounded-lg bg-ember p-4 text-sm font-medium text-midnight"
        >
          {bundle.errors.map((message) => (
            <li key={message}>{message}</li>
          ))}
        </ul>
      )}

      {(yamlWarnings.length > 0 ||
        hints.length > 0 ||
        serverWarnings.length > 0 ||
        bundle.warnings.length > 0) && (
        <ul
          aria-label="Stack warnings"
          className="space-y-1 rounded-lg border border-border bg-card p-4 text-sm"
        >
          {[
            ...new Set([
              ...yamlWarnings,
              ...hints,
              ...bundle.warnings,
              ...serverWarnings
                .filter((warning) => warning.code !== "unused_file")
                .map((warning) => warning.message),
            ]),
          ].map((message) => (
            <li key={message}>⚠ {message}</li>
          ))}
        </ul>
      )}

      {(filesQuery.isError || savedPageQuery.isError) && (
        <p role="alert" className="rounded-md bg-ember px-2 py-1 text-sm font-medium text-midnight">
          The saved app could not be loaded completely, so it cannot be saved yet.{" "}
          <button
            type="button"
            className="underline"
            onClick={() => {
              if (filesQuery.isError) void filesQuery.refetch();
              if (savedPageQuery.isError) void savedPageQuery.refetch();
            }}
          >
            Try again
          </button>
        </p>
      )}

      {error && (
        <p role="alert" className="rounded-md bg-ember px-2 py-1 text-sm font-medium text-midnight">
          {error}
        </p>
      )}

      {checked && (
        <div className="space-y-2">
          <p className="text-sm font-medium">
            The app checks out. This is the file devices get (images pinned on save):
          </p>
          <pre className="max-h-96 overflow-auto rounded-md border border-border bg-field p-3 text-xs">
            {checked}
          </pre>
        </div>
      )}

      {hub.field}
      {fromHub && (
        <p className="text-sm text-muted-foreground">
          This app is installed from MeteorHub, so devices get a new version once it is shown there.
        </p>
      )}
      <div className="flex flex-wrap gap-2">
        <Button onClick={() => void onSave(false)} disabled={!canSave}>
          {saving ? "Saving…" : "Save app"}
        </Button>
        {canDeploy && !fromHub && (
          <Button variant="secondary" onClick={() => void onSave(true)} disabled={!canSave}>
            Save and try on a device
          </Button>
        )}
        <Button variant="secondary" onClick={onCheck} disabled={!name.trim() || !services.length}>
          Check
        </Button>
        <Button
          variant="ghost"
          onClick={() =>
            saveFile(new File([yamlText], "compose.yaml", { type: "application/yaml" }))
          }
        >
          Download compose.yaml
        </Button>
      </div>
    </section>
  );
}
