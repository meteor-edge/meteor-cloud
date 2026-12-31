import { useEffect, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";

import { pruneArtifactVersions, type Artifact } from "@/api/fleet";
import { ApiError } from "@/api/http";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Loading } from "@/components/ui/loading";

const KEEP_REASONS: Record<string, string> = {
  deployed: "deployed (kept for history and rollbacks)",
  published: "shown in Meteor Imager",
  in_hub: "shown in MeteorHub",
};

type Props = {
  token: string;
  organizationId: string;
  artifact: Artifact;
  onClose: () => void;
  onDone: (deleted: number) => void;
};

/** Keep the newest N versions of an artifact: shows what goes before deleting anything. */
export function ArtifactCleanupDialog({ token, organizationId, artifact, onClose, onDone }: Props) {
  const [keep, setKeep] = useState("5");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const keepCount = Number(keep);
  const valid = Number.isInteger(keepCount) && keepCount >= 1;
  const previewQuery = useQuery({
    queryKey: ["artifact-prune", organizationId, artifact.id, keepCount, token],
    queryFn: () => pruneArtifactVersions(token, organizationId, artifact.id, keepCount, true),
    enabled: valid,
    retry: false,
  });
  const preview = previewQuery.data;
  // Focus moves into the dialog and back to what opened it when it closes.
  const keepInput = useRef<HTMLInputElement>(null);
  useEffect(() => {
    const opener = document.activeElement as HTMLElement | null;
    keepInput.current?.focus();
    return () => opener?.focus?.();
  }, []);

  async function confirm() {
    if (!preview) return;
    setBusy(true);
    setError(null);
    try {
      const result = await pruneArtifactVersions(
        token,
        organizationId,
        artifact.id,
        keepCount,
        false,
        // Exactly what this dialog showed; a change since then deletes nothing.
        preview.deleted.map((item) => item.id),
      );
      onDone(result.deleted.length);
    } catch (err) {
      if (err instanceof ApiError && err.status === 409) void previewQuery.refetch();
      setError(err instanceof ApiError ? err.message : "Could not delete the old versions.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4"
      onKeyDown={(event) => {
        if (event.key === "Escape" && !busy) onClose();
      }}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="cleanup-title"
        className="max-h-[90vh] w-full max-w-lg space-y-4 overflow-y-auto rounded-lg border border-border bg-card p-6 shadow-lg"
      >
        <h2 id="cleanup-title" className="text-lg font-semibold">
          Clean up old versions of {artifact.name}
        </h2>
        <label className="block space-y-1 text-sm">
          <span className="font-medium">Keep the newest</span>
          <Input
            type="number"
            min={1}
            value={keep}
            onChange={(event) => setKeep(event.target.value)}
            aria-label="Versions to keep"
            ref={keepInput}
            disabled={busy}
          />
        </label>
        {previewQuery.isFetching && !preview && <Loading size="sm" label="Checking…" />}
        {preview && (
          <div className="space-y-2 text-sm">
            {preview.deleted.length === 0 ? (
              <p className="text-muted-foreground">Nothing to delete.</p>
            ) : (
              <p>
                Deletes {preview.deleted.length} version{preview.deleted.length === 1 ? "" : "s"}:{" "}
                <span className="font-mono">
                  {preview.deleted.map((item) => item.version).join(", ")}
                </span>
                . This cannot be undone.
              </p>
            )}
            {preview.kept.length > 0 && (
              <ul className="list-disc pl-5 text-muted-foreground">
                {preview.kept.map((item) => (
                  <li key={item.id}>
                    <span className="font-mono">{item.version}</span> stays:{" "}
                    {KEEP_REASONS[item.reason] ?? item.reason}
                  </li>
                ))}
              </ul>
            )}
          </div>
        )}
        {(error || previewQuery.isError) && (
          <p className="text-sm text-destructive">
            {error ??
              (previewQuery.error instanceof ApiError
                ? previewQuery.error.message
                : "Could not check the versions.")}
          </p>
        )}
        <div className="flex justify-end gap-2">
          <Button type="button" variant="outline" onClick={onClose} disabled={busy}>
            Close
          </Button>
          <Button
            type="button"
            disabled={busy || !preview || preview.deleted.length === 0}
            onClick={() => void confirm()}
          >
            {busy ? "Deleting…" : `Delete ${preview?.deleted.length ?? 0}`}
          </Button>
        </div>
      </div>
    </div>
  );
}
