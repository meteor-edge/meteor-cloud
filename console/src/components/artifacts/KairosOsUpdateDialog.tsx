import { FormEvent, useEffect, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";

import { createArtifactVersion, listArtifacts, type Artifact } from "@/api/fleet";
import { ApiError } from "@/api/http";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

type KairosOsUpdateDialogProps = {
  token: string;
  organizationId: string;
  onClose: () => void;
  onCreated: (artifact: Artifact) => void;
};

const SELECT_CLASS =
  "flex h-10 w-full rounded-md border border-input bg-field text-foreground px-3 text-sm";
const ARTIFACT_NAME = /^[A-Za-z0-9][A-Za-z0-9._+-]{0,127}$/;

/**
 * Make an OS update from a Kairos image pushed to the organization's registry: the pushed
 * version (a docker artifact) gets an os_update version with engine kairos. Nothing is
 * uploaded; devices pull the image by its digest.
 */
export function KairosOsUpdateDialog({
  token,
  organizationId,
  onClose,
  onCreated,
}: KairosOsUpdateDialogProps) {
  const imagesQuery = useQuery({
    queryKey: ["artifacts", organizationId, "registry-images", token],
    queryFn: () =>
      listArtifacts(token, organizationId, {
        kind: "docker",
        source: "registry_image",
        page_size: 100,
      }),
  });
  const images = imagesQuery.data?.items ?? [];
  const [sourceId, setSourceId] = useState("");
  const source = images.find((item) => item.id === sourceId) ?? null;
  const [version, setVersion] = useState("");
  const [artifactName, setArtifactName] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const select = useRef<HTMLSelectElement>(null);
  useEffect(() => {
    const opener = document.activeElement as HTMLElement | null;
    select.current?.focus();
    return () => opener?.focus?.();
  }, []);

  function onPick(id: string) {
    setSourceId(id);
    const picked = images.find((item) => item.id === id);
    if (picked) {
      // The pushed tag is the natural OS version; both can still be changed.
      setVersion(picked.version);
      if (!artifactName)
        setArtifactName(`${picked.name}-${picked.version}`.replace(/[^A-Za-z0-9._+-]/g, "-"));
    }
  }

  async function onSubmit(event: FormEvent) {
    event.preventDefault();
    if (!source) {
      setError("Choose the pushed image.");
      return;
    }
    if (!ARTIFACT_NAME.test(artifactName)) {
      setError(
        "The OS name starts with a letter or digit and has only letters, digits and . _ + -",
      );
      return;
    }
    setError(null);
    setSaving(true);
    try {
      const created = await createArtifactVersion(token, organizationId, source.id, {
        version,
        kind: "os_update",
        spec: { engine: "kairos", artifact_name: artifactName },
      });
      onCreated(created);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not make the OS update.");
      setSaving(false);
    }
  }

  const title = "OS update from a registry image (Kairos)";
  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-overlay p-4"
      role="dialog"
      aria-modal="true"
      aria-label={title}
      onKeyDown={(event) => {
        if (event.key === "Escape" && !saving) onClose();
      }}
    >
      <form
        className="w-full max-w-lg space-y-4 rounded-lg border border-border bg-card p-6 shadow-glow"
        onSubmit={onSubmit}
      >
        <div>
          <h2 className="text-lg font-semibold">{title}</h2>
          <p className="mt-1 text-sm text-muted-foreground">
            Push the Kairos image to this organization&apos;s registry first (
            <code>meteorcli push</code> or <code>docker push</code>). Devices pull it by its digest;
            nothing is uploaded here.
          </p>
        </div>

        <div>
          <Label htmlFor="kairos-image">Pushed image</Label>
          <select
            id="kairos-image"
            ref={select}
            className={SELECT_CLASS}
            value={sourceId}
            onChange={(event) => onPick(event.target.value)}
            disabled={saving}
          >
            <option value="">
              {imagesQuery.isLoading
                ? "Loading images…"
                : images.length
                  ? "Choose an image"
                  : "No images in the registry yet"}
            </option>
            {images.map((item) => (
              <option key={item.id} value={item.id}>
                {item.name}:{item.version}
              </option>
            ))}
          </select>
          {source?.image_digest && (
            <p className="mt-1 break-all font-mono text-xs text-muted-foreground">
              {source.image_digest}
            </p>
          )}
        </div>

        <div className="grid gap-3 sm:grid-cols-2">
          <div>
            <Label htmlFor="kairos-version">Version</Label>
            <Input
              id="kairos-version"
              value={version}
              onChange={(event) => setVersion(event.target.value)}
              placeholder="e.g. 2.0"
              disabled={saving}
              required
            />
          </div>
          <div>
            <Label htmlFor="kairos-artifact-name">OS name (artifact_name)</Label>
            <Input
              id="kairos-artifact-name"
              value={artifactName}
              onChange={(event) => setArtifactName(event.target.value)}
              placeholder="e.g. meteor-os-2.0"
              disabled={saving}
              required
            />
          </div>
        </div>
        <p className="text-xs text-muted-foreground">
          The OS name must be the <code>artifact_name</code> in the image&apos;s{" "}
          <code>os-image.json</code>: a device keeps the update only when it boots that name.
        </p>

        {error && (
          <p className="rounded-md bg-ember px-2 py-1 text-sm font-medium text-midnight">{error}</p>
        )}

        <div className="flex justify-end gap-2">
          <Button type="button" variant="ghost" onClick={onClose} disabled={saving}>
            Cancel
          </Button>
          <Button type="submit" disabled={saving || !source}>
            {saving ? "Saving…" : "Make OS update"}
          </Button>
        </div>
      </form>
    </div>
  );
}
