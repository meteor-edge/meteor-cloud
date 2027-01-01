import { FormEvent, useEffect, useRef, useState } from "react";

import { createArtifactVersion, type Artifact } from "@/api/fleet";
import { ApiError } from "@/api/http";
import {
  parseSpecText,
  SPEC_EXAMPLES,
  specText as toSpecText,
  suggestNextVersion,
} from "@/components/artifacts/artifactTypes";
import { useKeepInHub } from "@/components/hub/useKeepInHub";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

type ArtifactNewVersionDialogProps = {
  token: string;
  organizationId: string;
  /** The version whose file or image the new version reuses. */
  source: Artifact;
  /** Suggested version number; defaults to the next number after the source version. */
  suggestedVersion?: string;
  onClose: () => void;
  /** notice: the version is saved, but MeteorHub could not show it. */
  onCreated: (artifact: Artifact, notice: string | null) => void;
};

/**
 * A new version with the same file or image and changed install defaults, so a large file
 * is not uploaded again just to change a port. Device types are copied from the source.
 */
export function ArtifactNewVersionDialog({
  token,
  organizationId,
  source,
  suggestedVersion,
  onClose,
  onCreated,
}: ArtifactNewVersionDialogProps) {
  const [version, setVersion] = useState(suggestedVersion ?? suggestNextVersion(source.version));
  const [spec, setSpec] = useState(toSpecText(source.spec));
  const [description, setDescription] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const takesSpec = Boolean(SPEC_EXAMPLES[source.kind]);
  const hub = useKeepInHub(token, source.id);
  const title = `New version of ${source.name}`;

  async function onSubmit(event: FormEvent) {
    event.preventDefault();
    const parsed = takesSpec ? parseSpecText(spec) : { spec: null };
    if ("error" in parsed) {
      setError(parsed.error);
      return;
    }
    setError(null);
    setSaving(true);
    try {
      const created = await createArtifactVersion(token, organizationId, source.id, {
        version,
        ...(takesSpec ? { spec: parsed.spec } : {}),
        description: description || null,
      });
      onCreated(created, await hub.keep(created.id));
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not create the version.");
      setSaving(false);
    }
  }

  // Focus moves into the dialog and back to what opened it when it closes.
  const versionInput = useRef<HTMLInputElement>(null);
  useEffect(() => {
    const opener = document.activeElement as HTMLElement | null;
    versionInput.current?.focus();
    return () => opener?.focus?.();
  }, []);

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
            Uses the same {source.source && source.source !== "file" ? "image" : "file"} as{" "}
            <span className="font-mono">{source.version}</span>. Nothing is uploaded.
          </p>
        </div>

        <div>
          <Label htmlFor="new-version">Version</Label>
          <Input
            id="new-version"
            value={version}
            onChange={(event) => setVersion(event.target.value)}
            placeholder="e.g. 1.4.1"
            disabled={saving}
            ref={versionInput}
            required
          />
        </div>

        {takesSpec && (
          <div>
            <Label htmlFor="new-version-spec">Install defaults (JSON)</Label>
            <textarea
              id="new-version-spec"
              className="min-h-[140px] w-full rounded-md border border-input bg-field px-3 py-2 font-mono text-sm"
              value={spec}
              onChange={(event) => setSpec(event.target.value)}
              placeholder={SPEC_EXAMPLES[source.kind]}
              spellCheck={false}
              disabled={saving}
            />
          </div>
        )}

        <div>
          <Label htmlFor="new-version-description">What changed</Label>
          <Input
            id="new-version-description"
            value={description}
            onChange={(event) => setDescription(event.target.value)}
            placeholder="Optional, e.g. port 8081"
            disabled={saving}
          />
        </div>

        {hub.field}

        {error && (
          <p className="rounded-md bg-ember px-2 py-1 text-sm font-medium text-midnight">{error}</p>
        )}

        <div className="flex justify-end gap-2">
          <Button type="button" variant="ghost" onClick={onClose} disabled={saving}>
            Cancel
          </Button>
          <Button type="submit" disabled={saving}>
            {saving ? "Creating…" : "Create version"}
          </Button>
        </div>
      </form>
    </div>
  );
}
