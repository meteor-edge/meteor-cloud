import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";

import { type Artifact, getStackUpdates, saveStack } from "@/api/fleet";
import { ApiError } from "@/api/http";
import { Button } from "@/components/ui/button";
import { nextStackVersion } from "@/lib/stackUpdates";

/** "web:1.4" from "registry.example.com/acme/web:1.4". */
function shortImage(image: string): string {
  return image.slice(image.lastIndexOf("/") + 1);
}

type Props = {
  token: string;
  organizationId: string;
  latest: Artifact;
  canManage: boolean;
  /** Awaited: the button stays busy until it is done (a refresh, a navigation). */
  onSaved: (artifact: Artifact) => void | Promise<void>;
};

/** Offers newer images pushed for the stack's services, and saves the next version with them. */
export function StackUpdateOffers({ token, organizationId, latest, canManage, onSaved }: Props) {
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const queryClient = useQueryClient();
  const queryKey = ["stack-updates", organizationId, latest.id, token];
  const query = useQuery({
    queryKey,
    queryFn: () => getStackUpdates(token, organizationId, latest.id),
  });
  const offers = query.data ?? [];
  if (!offers.length) return null;

  async function update() {
    setSaving(true);
    setError(null);
    try {
      const result = await saveStack(token, organizationId, nextStackVersion(latest, offers));
      // The new version has these images: nothing is offered any more, deployed or not.
      queryClient.setQueryData(queryKey, []);
      await onSaved(result.artifact);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not save the new version.");
    } finally {
      setSaving(false);
    }
  }

  return (
    <div
      aria-label="Stack updates"
      className="space-y-2 rounded-lg border border-border bg-card p-4 text-sm shadow-glow"
    >
      <p className="font-medium">Newer images were pushed for this stack.</p>
      <ul className="space-y-1">
        {offers.map((offer) => (
          <li key={offer.service}>
            <span className="font-medium">{offer.service}</span>:{" "}
            {offer.tag_moved ? (
              <>
                <span className="font-mono">{shortImage(offer.image)}</span> now points to a new
                image
              </>
            ) : (
              <>
                <span className="font-mono">{shortImage(offer.current_image)}</span> →{" "}
                <span className="font-mono">{shortImage(offer.image)}</span>
              </>
            )}{" "}
            <span className="text-muted-foreground">
              (pushed {new Date(offer.pushed_at).toLocaleString()})
            </span>
          </li>
        ))}
      </ul>
      {canManage && (
        <Button size="sm" onClick={update} disabled={saving}>
          {saving
            ? "Saving…"
            : offers.length === 1
              ? `Update stack to ${shortImage(offers[0].image)}`
              : "Update stack to these images"}
        </Button>
      )}
      <p className="text-xs text-muted-foreground">
        Saves the next version. Devices change only when you deploy it.
      </p>
      {error && (
        <p role="alert" className="rounded-md bg-ember px-2 py-1 font-medium text-midnight">
          {error}
        </p>
      )}
    </div>
  );
}
