import { ApiError, apiRequest, type ApiErrorBody } from "@/api/http";
import type {
  Artifact,
  ArtifactKind,
  ArtifactListParams,
  ArtifactPackage,
  ArtifactPackageListParams,
  Page,
} from "@/api/fleet/types";
import { resolveApiBaseUrl } from "@/lib/apiBase";
import type { StackService } from "@/lib/stackCompose";

export type ArtifactUploadPayload = {
  file: File;
  name: string;
  version: string;
  kind: ArtifactKind;
  /** Install defaults, checked by the server against the kind (docker, docker_compose, systemd). */
  spec?: Record<string, unknown> | null;
  /** Device types the artifact is for; none means not hardware-specific. */
  device_type_ids?: string[];
  description?: string | null;
  /** OS images only: list it in Meteor Imager (public, no login). */
  published?: boolean;
  /** systemd bundles: false drops what the program prints (errors are kept). Default true. */
  keep_logs?: boolean;
};

/** Encode filters, omitting null, undefined, and empty strings; include '?' only when needed. */
function buildQuery(params: ArtifactListParams | ArtifactPackageListParams): string {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== null && value !== "") {
      search.set(key, String(value));
    }
  }
  const query = search.toString();
  return query ? `?${query}` : "";
}

/**
 * Fetch a one-based artifact page. Version and name/file-name search use case-insensitive
 * SQL LIKE matching. API, network, and response parsing errors reject the promise.
 */
export function listArtifacts(
  token: string,
  organizationId: string,
  params: ArtifactListParams = {},
): Promise<Page<Artifact>> {
  return apiRequest<Page<Artifact>>(
    `/api/v1/organizations/${organizationId}/artifacts${buildQuery(params)}`,
    { token },
  );
}

/** Artifacts grouped by kind and name, newest upload first, with version and device counts. */
export function listArtifactPackages(
  token: string,
  organizationId: string,
  params: ArtifactPackageListParams = {},
): Promise<Page<ArtifactPackage>> {
  return apiRequest<Page<ArtifactPackage>>(
    `/api/v1/organizations/${organizationId}/artifacts/packages${buildQuery(params)}`,
    { token },
  );
}

export type ArtifactVersionPayload = {
  version: string;
  /** Only between docker and os_update, for an image in the registry (a Kairos OS). */
  kind?: ArtifactKind;
  /** Omit to copy the source version's install defaults; null clears them. */
  spec?: Record<string, unknown> | null;
  /** Omit to copy the source version's device types. */
  device_type_ids?: string[];
  description?: string | null;
};

/** New version with the same file or image and changed settings; nothing is uploaded. */
export function createArtifactVersion(
  token: string,
  organizationId: string,
  artifactId: string,
  payload: ArtifactVersionPayload,
): Promise<Artifact> {
  return apiRequest<Artifact>(
    `/api/v1/organizations/${organizationId}/artifacts/${artifactId}/versions`,
    { method: "POST", token, body: payload },
  );
}

/** One artifact's metadata, including how many Deploys installed it. */
export function getArtifact(
  token: string,
  organizationId: string,
  artifactId: string,
): Promise<Artifact> {
  return apiRequest<Artifact>(`/api/v1/organizations/${organizationId}/artifacts/${artifactId}`, {
    token,
  });
}

/** Show or hide an OS image in Meteor Imager (public list and download, no login). */
export function setArtifactPublished(
  token: string,
  organizationId: string,
  artifactId: string,
  published: boolean,
): Promise<Artifact> {
  return apiRequest<Artifact>(`/api/v1/organizations/${organizationId}/artifacts/${artifactId}`, {
    method: "PATCH",
    token,
    body: { published },
  });
}

/** Change which device types an artifact is for; an empty list means any device. */
export function setArtifactDeviceTypes(
  token: string,
  organizationId: string,
  artifactId: string,
  deviceTypeIds: string[],
): Promise<Artifact> {
  return apiRequest<Artifact>(`/api/v1/organizations/${organizationId}/artifacts/${artifactId}`, {
    method: "PATCH",
    token,
    body: { device_type_ids: deviceTypeIds },
  });
}

/** Delete artifact metadata and request content cleanup; reject on API, network, or parsing errors. */
export function deleteArtifact(
  token: string,
  organizationId: string,
  artifactId: string,
): Promise<void> {
  return apiRequest<void>(`/api/v1/organizations/${organizationId}/artifacts/${artifactId}`, {
    method: "DELETE",
    token,
  });
}

/**
 * Every version of the artifact (kind and name) of this version, or none when one was deployed,
 * or when there are no longer `expectedCount` versions (the number the user confirmed).
 */
export function deleteArtifactAllVersions(
  token: string,
  organizationId: string,
  artifactId: string,
  expectedCount: number,
): Promise<void> {
  return apiRequest<void>(
    `/api/v1/organizations/${organizationId}/artifacts/${artifactId}?all_versions=true&expected_count=${expectedCount}`,
    { method: "DELETE", token },
  );
}

/**
 * Uploads with XMLHttpRequest because fetch cannot report upload progress,
 * which matters for multi-gigabyte OS images.
 *
 * Progress reports bytes sent in the multipart request, including form overhead;
 * reaching total does not mean server storage has finished. Progress is reported
 * only when the browser can compute the total. Resolves after a successful HTTP
 * response; malformed response JSON becomes null. Rejects with ApiError for HTTP
 * failures, network errors, or cancellation via signal (including an already aborted signal).
 */
export function uploadArtifact(
  token: string,
  organizationId: string,
  payload: ArtifactUploadPayload,
  options: {
    onProgress?: (progress: { loaded: number; total: number }) => void;
    signal?: AbortSignal;
  } = {},
): Promise<Artifact> {
  const form = new FormData();
  form.set("name", payload.name);
  form.set("version", payload.version);
  form.set("kind", payload.kind);
  if (payload.spec) {
    form.set("spec", JSON.stringify(payload.spec));
  }
  for (const deviceTypeId of payload.device_type_ids ?? []) {
    form.append("device_type_ids", deviceTypeId);
  }
  if (payload.description) {
    form.set("description", payload.description);
  }
  if (payload.keep_logs === false) {
    form.set("keep_logs", "false");
  }
  if (payload.published) {
    form.set("published", "true");
  }
  form.set("file", payload.file, payload.file.name);

  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", `${resolveApiBaseUrl()}/api/v1/organizations/${organizationId}/artifacts`);
    xhr.setRequestHeader("Authorization", `Bearer ${token}`);
    xhr.setRequestHeader("Accept", "application/json");

    xhr.upload.onprogress = (event) => {
      if (event.lengthComputable) {
        options.onProgress?.({ loaded: event.loaded, total: event.total });
      }
    };
    xhr.onload = () => {
      let data: unknown;
      try {
        data = xhr.responseText ? JSON.parse(xhr.responseText) : null;
      } catch {
        data = null;
      }
      if (xhr.status >= 200 && xhr.status < 300) {
        resolve(data as Artifact);
        return;
      }
      const body = data as ApiErrorBody | null;
      reject(
        new ApiError(
          xhr.status,
          body?.error?.code ?? "request_failed",
          body?.error?.message ?? `Upload failed with status ${xhr.status}`,
        ),
      );
    };
    xhr.onerror = () => reject(new ApiError(0, "network_error", "The upload could not be sent."));
    xhr.onabort = () => reject(new ApiError(0, "aborted", "The upload was cancelled."));
    if (options.signal?.aborted) {
      reject(new ApiError(0, "aborted", "The upload was cancelled."));
      return;
    }
    options.signal?.addEventListener("abort", () => xhr.abort(), { once: true });

    xhr.send(form);
  });
}

/**
 * Starts a browser download with a short-lived ticket, so large files stream to
 * disk instead of being buffered in memory.
 */
export async function downloadArtifact(
  token: string,
  organizationId: string,
  artifactId: string,
): Promise<void> {
  const link = await apiRequest<{ url: string; ticket: string; expires_at: string }>(
    `/api/v1/organizations/${organizationId}/artifacts/${artifactId}/download-link`,
    { method: "POST", token },
  );
  // A form POST keeps the ticket out of the URL (history, download list, proxy logs).
  const form = document.createElement("form");
  form.method = "POST";
  form.action = `${resolveApiBaseUrl()}${link.url}`;
  form.style.display = "none";
  const field = document.createElement("input");
  field.type = "hidden";
  field.name = "ticket";
  field.value = link.ticket;
  form.append(field);
  document.body.append(form);
  form.submit();
  form.remove();
}

/** A device with a version of an artifact installed, and the Deploy it came with. */
export type RunningDevice = {
  device_id: string;
  device_name: string;
  artifact_id: string;
  version: string;
  workload_key: string;
  deployment_id: string;
  deployment_name: string | null;
  deployed_at: string;
};

/** Devices with any version of this artifact installed, newest Deploy first. */
export function listRunningDevices(
  token: string,
  organizationId: string,
  artifactId: string,
): Promise<RunningDevice[]> {
  return apiRequest<RunningDevice[]>(
    `/api/v1/organizations/${organizationId}/artifacts/${artifactId}/devices`,
    { token },
  );
}

export type ArtifactPruneResult = {
  dry_run: boolean;
  deleted: { id: string; version: string; created_at: string }[];
  kept: { id: string; version: string; created_at: string; reason: "deployed" | "published" }[];
};

/** Delete versions older than the newest `keep` (not deployed or published ones); dry run by default. */
export function pruneArtifactVersions(
  token: string,
  organizationId: string,
  artifactId: string,
  keep: number,
  dryRun = true,
  /** What the preview listed: the server deletes exactly these, or nothing (409) if they changed. */
  expectedIds?: string[],
): Promise<ArtifactPruneResult> {
  return apiRequest<ArtifactPruneResult>(
    `/api/v1/organizations/${organizationId}/artifacts/${artifactId}/prune`,
    {
      method: "POST",
      token,
      body: { keep, dry_run: dryRun, ...(expectedIds ? { expected_ids: expectedIds } : {}) },
    },
  );
}

export type AppSettingType = "text" | "number" | "switch" | "choice" | "password";

/** A question of the Deploy form; the answer is the value of the variable `name`. */
export type AppSetting = {
  name: string;
  label: string;
  type: AppSettingType;
  help: string;
  required: boolean;
  default: string | null;
  options: { value: string; label: string }[];
};

/** The port of the app's web page inside its container, and which service of a stack has it. */
export type AppWeb = { port: number; service: string | null };

/** What an artifact version shows and asks for: README, icon, labelled settings. */
export type AppPage = {
  summary: string;
  readme: string;
  /** An SVG file's text. */
  icon: string | null;
  web: AppWeb | null;
  settings: AppSetting[];
};

export function getAppPage(
  token: string,
  organizationId: string,
  artifactId: string,
): Promise<AppPage> {
  return apiRequest<AppPage>(
    `/api/v1/organizations/${organizationId}/artifacts/${artifactId}/page`,
    { token },
  );
}

/** Replaces the page of a version; its content and its Deploys stay as they are. */
export function saveAppPage(
  token: string,
  organizationId: string,
  artifactId: string,
  page: AppPage,
): Promise<AppPage> {
  return apiRequest<AppPage>(
    `/api/v1/organizations/${organizationId}/artifacts/${artifactId}/page`,
    { method: "PUT", token, body: page },
  );
}

/** A stack version from the stack builder (POST …/artifacts/stacks). */
/** What the registry says about an image of an app being made. */
export type ImageCheck = {
  image: string;
  /** missing: devices cannot pull it. unknown: it could not be looked up (message says why). */
  status: "ok" | "missing" | "unknown";
  message: string | null;
  architectures: string[];
  /** CPUs of the devices it is for that the image has no build for. */
  missing_architectures: string[];
  ports: string[];
  volumes: string[];
};

export function checkImages(
  token: string,
  organizationId: string,
  images: string[],
  deviceTypeIds: string[],
): Promise<ImageCheck[]> {
  return apiRequest<ImageCheck[]>(
    `/api/v1/organizations/${organizationId}/artifacts/images/check`,
    { method: "POST", token, body: { images, device_type_ids: deviceTypeIds } },
  );
}

/** An app of one container from a public registry. */
export function createImageArtifact(
  token: string,
  organizationId: string,
  payload: {
    image: string;
    name: string;
    version: string;
    device_type_ids: string[];
    spec: Record<string, unknown>;
    page?: Partial<AppPage>;
  },
): Promise<Artifact> {
  return apiRequest<Artifact>(`/api/v1/organizations/${organizationId}/artifacts/images`, {
    method: "POST",
    token,
    body: payload,
  });
}

export type StackSavePayload = {
  name: string;
  /** Omit for the next whole number. */
  version?: string;
  project_name?: string;
  services: StackService[];
  env?: Record<string, string>;
  /** ${NAME}s whose values are given, encrypted, with each deploy. */
  secret_env?: string[];
  /** The stack's health check and MeteorCloud settings, kept from the version it is based on. */
  health_check?: Record<string, unknown>;
  meteorcloud?: Record<string, unknown>;
  device_type_ids?: string[];
  description?: string | null;
  /** Files shipped next to compose.yaml; services mount them with "./path:/in/container". */
  files?: StackFilePayload[];
  /** The version whose files `keep` entries copy. */
  files_from?: string;
  /** Fields left out come from README.md and icon.svg in files, then from the newest version. */
  page?: Partial<AppPage>;
};

/** A file of a stack in a save: its content, or keep to copy it from files_from. */
export type StackFilePayload = { path: string; content_base64?: string; keep?: boolean };

/** A file of a stack version or an imported archive. */
export type StackFileInfo = {
  path: string;
  size_bytes: number;
  sha256: string;
  /** Small UTF-8 files only; others are shown by size and hash. */
  text: string | null;
  /** Imports only. */
  content_base64?: string | null;
};

export type StackImportResult = {
  compose_file: string;
  compose: string;
  files: StackFileInfo[];
  env_files: { path: string; values: Record<string, string> }[];
  warnings: string[];
};

/** The files a stack version ships next to compose.yaml. */
export async function getStackFiles(
  token: string,
  organizationId: string,
  artifactId: string,
): Promise<StackFileInfo[]> {
  const result = await apiRequest<{ files: StackFileInfo[] }>(
    `/api/v1/organizations/${organizationId}/artifacts/${artifactId}/stack-files`,
    { token },
  );
  return result.files;
}

/** Read a .zip or .tar.gz (compose.yaml and files) for the builder; nothing is saved. */
export async function importStackArchive(
  token: string,
  organizationId: string,
  file: File,
): Promise<StackImportResult> {
  const form = new FormData();
  form.set("file", file, file.name);
  const response = await fetch(
    `${resolveApiBaseUrl()}/api/v1/organizations/${organizationId}/artifacts/stacks/import`,
    { method: "POST", headers: { Authorization: `Bearer ${token}` }, body: form },
  );
  const text = await response.text();
  const data = text ? (JSON.parse(text) as unknown) : null;
  if (!response.ok) {
    const body = data as { error?: { code?: string; message?: string } } | null;
    throw new ApiError(
      response.status,
      body?.error?.code ?? "import_failed",
      body?.error?.message ?? `Import failed with status ${response.status}`,
    );
  }
  return data as StackImportResult;
}

export type StackWarning = {
  code: string;
  message: string;
  service?: string | null;
  field?: string | null;
};

export type StackSaveResult = { artifact: Artifact; compose: string; warnings: StackWarning[] };
export type StackPreviewResult = {
  spec: Record<string, unknown>;
  compose: string;
  warnings: StackWarning[];
};

/** Save a stack version: images pinned to digests, Compose file rendered and stored. */
export function saveStack(
  token: string,
  organizationId: string,
  payload: StackSavePayload,
): Promise<StackSaveResult> {
  return apiRequest<StackSaveResult>(`/api/v1/organizations/${organizationId}/artifacts/stacks`, {
    method: "POST",
    token,
    body: payload,
  });
}

/** A newer image pushed for one of a stack's services. */
export type StackUpdateOffer = {
  service: string;
  current_image: string;
  current_digest: string | null;
  image: string;
  digest: string;
  pushed_at: string;
  /** The service's own tag now points to another image. */
  tag_moved: boolean;
};

/** Newer images pushed for a stack version's services ("Update stack to web:1.5?"). */
export function getStackUpdates(
  token: string,
  organizationId: string,
  artifactId: string,
): Promise<StackUpdateOffer[]> {
  return apiRequest<StackUpdateOffer[]>(
    `/api/v1/organizations/${organizationId}/artifacts/${artifactId}/stack-updates`,
    { token },
  );
}

/** Validate a stack and render its Compose file without saving it. */
export function previewStack(
  token: string,
  organizationId: string,
  payload: StackSavePayload,
): Promise<StackPreviewResult> {
  return apiRequest<StackPreviewResult>(
    `/api/v1/organizations/${organizationId}/artifacts/stacks/preview`,
    { method: "POST", token, body: payload },
  );
}

/** The text of a file artifact (a Compose file the stack builder opens). */
export async function downloadArtifactText(
  token: string,
  organizationId: string,
  artifactId: string,
): Promise<string> {
  const response = await fetch(
    `${resolveApiBaseUrl()}/api/v1/organizations/${organizationId}/artifacts/${artifactId}/download`,
    { headers: { Authorization: `Bearer ${token}` } },
  );
  if (!response.ok) {
    throw new ApiError(
      response.status,
      "download_failed",
      `Download failed with status ${response.status}`,
    );
  }
  return response.text();
}

/** A line of the unit the device installs: rewritten from the uploaded ``was``, or added. */
export type SystemdUnitLine = {
  text: string;
  change: "rewritten" | "added" | null;
  was: string | null;
};

/** An uploaded systemd file, read as an upload would read it; nothing is saved. */
export type SystemdInspection = {
  kind: "unit" | "bundle";
  file_name: string;
  /** The unit's path in the archive. */
  unit_path: string | null;
  unit_name: string | null;
  /** Where the files are on the device, and the data folder kept between versions. */
  app_dir: string | null;
  data_dir: string | null;
  /** The unit as uploaded. */
  unit: string | null;
  lines: SystemdUnitLine[];
  files: { path: string; size_bytes: number; executable: boolean }[];
  /** Would refuse the upload. */
  problems: string[];
  warnings: string[];
};

/** Read a .service file or a systemd bundle for the upload dialog's review step. */
export async function inspectSystemdFile(
  token: string,
  organizationId: string,
  file: File,
  unitName?: string | null,
  keepLogs = true,
  artifactName?: string,
): Promise<SystemdInspection> {
  const form = new FormData();
  form.set("file", file, file.name);
  if (artifactName) {
    form.set("name", artifactName);
  }
  if (!keepLogs) {
    form.set("keep_logs", "false");
  }
  if (unitName) {
    form.set("unit_name", unitName);
  }
  const response = await fetch(
    `${resolveApiBaseUrl()}/api/v1/organizations/${organizationId}/artifacts/systemd/inspect`,
    { method: "POST", headers: { Authorization: `Bearer ${token}` }, body: form },
  );
  const text = await response.text();
  const data = text ? (JSON.parse(text) as unknown) : null;
  if (!response.ok) {
    const body = data as { error?: { code?: string; message?: string } } | null;
    throw new ApiError(
      response.status,
      body?.error?.code ?? "inspect_failed",
      body?.error?.message ?? `Checking the file failed with status ${response.status}`,
    );
  }
  return data as SystemdInspection;
}
