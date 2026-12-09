import { FormEvent, useEffect, useRef, useState } from "react";

import {
  inspectSystemdFile,
  uploadArtifact,
  type Artifact,
  type ArtifactKind,
  type DeviceType,
  type SystemdInspection,
} from "@/api/fleet";
import { ApiError } from "@/api/http";
import {
  ARTIFACT_KIND_LABELS,
  artifactDeviceTypeIds,
  parseSpecText,
  SPEC_EXAMPLES,
  specText as toSpecText,
  suggestNextVersion,
  UPLOAD_ACCEPT,
  uploadKindProblem,
} from "@/components/artifacts/artifactTypes";
import { DeviceTypeChecklist } from "@/components/artifacts/DeviceTypeChecklist";
import { SystemdLayoutGuide, SystemdReview } from "@/components/artifacts/SystemdBundle";
import { UploadProgress, type UploadProgressState } from "@/components/artifacts/UploadProgress";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { cn, formatBytes } from "@/lib/utils";

type ArtifactUploadDialogProps = {
  token: string;
  organizationId: string;
  deviceTypes: DeviceType[];
  /** The kind to upload: fixed by where the dialog was opened (a kind tab, a device type). */
  defaultType?: ArtifactKind;
  /** When set, the artifact is bound to this device type and the picker is hidden. */
  fixedDeviceType?: DeviceType;
  /** Owners and admins only: offers "Show in Meteor Imager" for OS images. */
  canPublish?: boolean;
  /**
   * Upload the next version of this artifact: name and kind are fixed, device types and
   * install defaults are copied, and the version field suggests the next number.
   */
  basedOn?: Artifact;
  onClose: () => void;
  onUploaded: (artifact: Artifact) => void;
};

/** Speed is averaged over this window so the estimate reacts to changes without jitter. */
const SPEED_WINDOW_MS = 5000;
const MIN_SPEED_SAMPLE_MS = 1000;

/**
 * The settings a new OS update version keeps from the last one. What the OS is (its
 * artifact_name and boards) is read from the new .mender file instead.
 */
function initialSpec(basedOn: Artifact | undefined): Record<string, unknown> | null | undefined {
  if (basedOn?.kind !== "os_update" || !basedOn.spec) return basedOn?.spec;
  const { commit_timeout_seconds, min_agent_version } = basedOn.spec;
  const kept = Object.fromEntries(
    Object.entries({ commit_timeout_seconds, min_agent_version }).filter(
      ([, value]) => value !== undefined && value !== null,
    ),
  );
  return Object.keys(kept).length ? kept : null;
}

/**
 * Collect metadata and upload a file with progress and optional fixed device type assignment.
 * Confirm cancellation during upload, warn before tab unload, and abort when unmounted.
 * Report upload failures in the dialog; call onUploaded after the server responds successfully.
 */
export function ArtifactUploadDialog({
  token,
  organizationId,
  deviceTypes,
  defaultType = "os_image",
  fixedDeviceType,
  canPublish = false,
  basedOn,
  onClose,
  onUploaded,
}: ArtifactUploadDialogProps) {
  const [file, setFile] = useState<File | null>(null);
  const [name, setName] = useState(basedOn?.name ?? "");
  const [version, setVersion] = useState(suggestNextVersion(basedOn?.version));
  const type: ArtifactKind = basedOn?.kind ?? defaultType;
  const [deviceTypeIds, setDeviceTypeIds] = useState<string[]>(
    fixedDeviceType ? [fixedDeviceType.id] : basedOn ? artifactDeviceTypeIds(basedOn) : [],
  );
  const [description, setDescription] = useState("");
  const [specText, setSpecText] = useState(toSpecText(initialSpec(basedOn)));
  const [published, setPublished] = useState(false);
  const [progress, setProgress] = useState<UploadProgressState | null>(null);
  const [error, setError] = useState<string | null>(null);
  // systemd: the file as the server read it; shown as a review step before the upload.
  const [review, setReview] = useState<SystemdInspection | null>(null);
  const [checking, setChecking] = useState(false);
  // systemd bundles: what the program prints is its log (the journal; the device's Logs tab).
  const [keepLogs, setKeepLogs] = useState(true);
  const abortRef = useRef<AbortController | null>(null);
  const samplesRef = useRef<{ at: number; loaded: number }[]>([]);

  useEffect(() => () => abortRef.current?.abort(), []);

  // A check answers for the inputs it was sent: one that ends after they changed is dropped.
  const inputsRef = useRef(0);
  useEffect(() => {
    inputsRef.current += 1;
  }, [file, keepLogs, name, specText, type]);

  const uploading = progress !== null;

  useEffect(() => {
    if (!uploading) {
      return;
    }
    // Closing or reloading the tab would abort a long upload.
    const warn = (event: BeforeUnloadEvent) => event.preventDefault();
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [uploading]);

  /** Estimate bytes/second over recent samples, leaving speed unknown for the first second. */
  function onProgress({ loaded, total }: { loaded: number; total: number }) {
    const now = performance.now();
    const samples = samplesRef.current;
    samples.push({ at: now, loaded });
    while (samples.length > 2 && now - samples[1].at > SPEED_WINDOW_MS) {
      samples.shift();
    }
    const oldest = samples[0];
    const elapsedMs = now - oldest.at;
    const bytesPerSecond =
      elapsedMs >= MIN_SPEED_SAMPLE_MS ? ((loaded - oldest.loaded) * 1000) / elapsedMs : null;
    setProgress({ loaded, total, bytesPerSecond });
  }
  const title = review
    ? `Review ${file?.name ?? "the file"}`
    : basedOn
      ? `Upload new version of ${basedOn.name}`
      : fixedDeviceType
        ? `Upload ${ARTIFACT_KIND_LABELS[type]} for ${fixedDeviceType.name}`
        : `Upload ${ARTIFACT_KIND_LABELS[type]}`;

  async function onSubmit(event: FormEvent) {
    event.preventDefault();
    if (!file) {
      setError("Choose a file to upload.");
      return;
    }
    const wrongKind = uploadKindProblem(type, file.name);
    if (wrongKind) {
      setError(wrongKind);
      return;
    }
    const takesSpec = type in SPEC_EXAMPLES;
    const parsed = takesSpec ? parseSpecText(specText) : { spec: null };
    if ("error" in parsed) {
      setError(parsed.error);
      return;
    }
    setError(null);
    if (type === "systemd" && !review) {
      // Read the file first: its tree, the unit the device gets, and what is wrong with it.
      const unitName = parsed.spec?.unit_name;
      const sent = inputsRef.current;
      setChecking(true);
      try {
        const found = await inspectSystemdFile(
          token,
          organizationId,
          file,
          typeof unitName === "string" ? unitName : null,
          keepLogs,
          name,
        );
        if (sent === inputsRef.current) setReview(found);
      } catch (err) {
        if (sent === inputsRef.current) {
          setError(err instanceof ApiError ? err.message : "Checking the file failed.");
        }
      } finally {
        setChecking(false);
      }
      return;
    }
    samplesRef.current = [{ at: performance.now(), loaded: 0 }];
    setProgress({ loaded: 0, total: file.size, bytesPerSecond: null });
    abortRef.current = new AbortController();
    try {
      const artifact = await uploadArtifact(
        token,
        organizationId,
        {
          file,
          name,
          version,
          kind: type,
          spec: parsed.spec,
          device_type_ids: deviceTypeIds,
          description: description || null,
          published: canPublish && type === "os_image" && published,
          ...(type === "systemd" && !keepLogs ? { keep_logs: false } : {}),
        },
        { onProgress, signal: abortRef.current.signal },
      );
      onUploaded(artifact);
    } catch (err) {
      setProgress(null);
      if (err instanceof ApiError && err.code === "aborted") {
        return;
      }
      setError(err instanceof ApiError ? err.message : "Upload failed.");
    }
  }

  function onCancel() {
    if (uploading && !window.confirm("Cancel this upload? Progress will be lost.")) {
      return;
    }
    abortRef.current?.abort();
    onClose();
  }

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-overlay p-4"
      role="dialog"
      aria-modal="true"
      aria-label={title}
    >
      <form
        className={cn(
          "max-h-[calc(100vh-2rem)] w-full space-y-4 overflow-y-auto rounded-lg border border-border bg-card p-6 shadow-glow",
          review ? "max-w-3xl" : "max-w-lg",
        )}
        onSubmit={onSubmit}
      >
        <div>
          <h2 className="text-lg font-semibold">{title}</h2>
          <p className="mt-1 text-sm text-muted-foreground">
            {review
              ? `${name} ${version}: check what devices will get, then upload.`
              : basedOn
                ? `Latest is ${basedOn.version}. Settings are copied from it; change what you need.`
                : "The file is stored in object storage. Size and SHA-256 checksum are computed on upload."}
          </p>
        </div>

        {review && <SystemdReview found={review} />}

        {/* Kept while reviewing (hidden), so Back finds the form as it was. */}
        <div className={review ? "hidden" : "space-y-4"}>
          <div>
            <Label htmlFor="artifact-file">File</Label>
            <Input
              id="artifact-file"
              type="file"
              accept={UPLOAD_ACCEPT[type]}
              disabled={uploading}
              onChange={(event) => {
                const selected = event.target.files?.[0] ?? null;
                setFile(selected);
                setError(selected ? uploadKindProblem(type, selected.name) : null);
                if (selected && !name) {
                  setName(selected.name.replace(/\.[^.]+$/, ""));
                }
              }}
            />
            {file && (
              <p className="mt-1 text-xs text-muted-foreground">
                {file.name} · {formatBytes(file.size)}
              </p>
            )}
            {type === "systemd" && <SystemdLayoutGuide name={name} />}
            {type === "os_update" && (
              <p className="mt-1 text-xs text-muted-foreground">
                The .mender file from mender-convert. The name the new OS boots as (artifact_name)
                and the boards it is for are read from the file.
              </p>
            )}
          </div>

          <div className="grid gap-3 sm:grid-cols-2">
            <div>
              <Label htmlFor="artifact-name">Name</Label>
              <Input
                id="artifact-name"
                value={name}
                onChange={(event) => setName(event.target.value)}
                placeholder="e.g. MeteorCloud OS"
                disabled={uploading}
                readOnly={Boolean(basedOn)}
                required
              />
            </div>
            <div>
              <Label htmlFor="artifact-version">Version</Label>
              <Input
                id="artifact-version"
                value={version}
                onChange={(event) => setVersion(event.target.value)}
                placeholder="e.g. 1.1.0"
                disabled={uploading}
                required
              />
            </div>
          </div>

          {!fixedDeviceType && (
            <DeviceTypeChecklist
              deviceTypes={deviceTypes}
              selected={deviceTypeIds}
              onChange={setDeviceTypeIds}
              disabled={uploading}
            />
          )}

          <div>
            <Label htmlFor="artifact-description">Description</Label>
            <Input
              id="artifact-description"
              value={description}
              onChange={(event) => setDescription(event.target.value)}
              placeholder="Optional release notes"
              disabled={uploading}
            />
          </div>

          {type === "systemd" && (
            <label className="flex items-start gap-2 text-sm">
              <input
                type="checkbox"
                className="mt-1"
                checked={keepLogs}
                onChange={(event) => setKeepLogs(event.target.checked)}
                disabled={uploading}
              />
              <span>
                Keep what it prints as logs
                <span className="block text-xs text-muted-foreground">
                  The program just prints (echo, print); MeteorCloud keeps it and shows it in the
                  device&apos;s Logs tab, rotated automatically. No log files or paths to set up.
                  Unticked, only errors are kept.
                </span>
              </span>
            </label>
          )}

          {SPEC_EXAMPLES[type] &&
            (() => {
              const field = (
                <div>
                  <Label htmlFor="artifact-spec">Install defaults (JSON, optional)</Label>
                  <textarea
                    id="artifact-spec"
                    className="min-h-[96px] w-full rounded-md border border-input bg-field px-3 py-2 font-mono text-sm"
                    value={specText}
                    onChange={(event) => setSpecText(event.target.value)}
                    placeholder={SPEC_EXAMPLES[type]}
                    spellCheck={false}
                    disabled={uploading}
                  />
                  <p className="mt-1 text-xs text-muted-foreground">
                    Saved with this version and never changed afterwards: a change is a new version.
                  </p>
                </div>
              );
              if (type === "os_update") {
                return (
                  <details
                    className="rounded-md border border-border px-3 py-2 text-sm"
                    open={Boolean(specText.trim())}
                  >
                    <summary className="cursor-pointer font-medium">Advanced settings</summary>
                    <p className="mt-2 text-xs text-muted-foreground">
                      Optional. <code>commit_timeout_seconds</code> is how long the new OS has to
                      pass its checks (60–3600, default 600); devices with a meteorcli older than{" "}
                      <code>min_agent_version</code> are skipped;{" "}
                      <code>compatible_device_types</code> narrows the boards the file names.
                    </p>
                    <div className="mt-2">{field}</div>
                  </details>
                );
              }
              if (type !== "systemd") {
                return field;
              }
              // Rarely needed for systemd: the unit name comes from the .service file.
              return (
                <details
                  className="rounded-md border border-border px-3 py-2 text-sm"
                  open={Boolean(specText.trim())}
                >
                  <summary className="cursor-pointer font-medium">Advanced settings</summary>
                  <p className="mt-2 text-xs text-muted-foreground">
                    Not needed for most units. The unit is named after the .service file (or the
                    Name above), and the unit starts after install. Set <code>unit_name</code> to
                    use another name, <code>&quot;start&quot;: false</code> to install it without
                    starting, or a <code>health_check</code>.
                  </p>
                  <div className="mt-2">{field}</div>
                </details>
              );
            })()}

          {canPublish && type === "os_image" && (
            <label className="flex items-start gap-2 text-sm">
              <input
                type="checkbox"
                className="mt-1"
                checked={published}
                onChange={(event) => setPublished(event.target.checked)}
                disabled={uploading}
              />
              <span>
                Show in Meteor Imager
                <span className="block text-xs text-muted-foreground">
                  Anyone who can reach this server can list and download the image without signing
                  in.
                </span>
              </span>
            </label>
          )}
        </div>

        {progress && file && <UploadProgress fileName={file.name} state={progress} />}

        {error && (
          <p className="rounded-md bg-ember px-2 py-1 text-sm font-medium text-midnight">{error}</p>
        )}

        <div className="flex justify-end gap-2">
          <Button type="button" variant="ghost" onClick={onCancel}>
            {uploading ? "Cancel upload" : "Cancel"}
          </Button>
          {review && (
            <Button
              type="button"
              variant="outline"
              disabled={uploading}
              onClick={() => {
                setReview(null);
                setError(null);
              }}
            >
              Back
            </Button>
          )}
          {type === "systemd" && !review ? (
            <Button type="submit" disabled={checking}>
              {checking ? "Checking…" : "Next: review"}
            </Button>
          ) : (
            <Button type="submit" disabled={uploading || Boolean(review?.problems.length)}>
              {uploading ? "Uploading…" : "Upload"}
            </Button>
          )}
        </div>
      </form>
    </div>
  );
}
