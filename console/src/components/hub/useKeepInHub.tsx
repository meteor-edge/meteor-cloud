import { useState, type ReactNode } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";

import { isPlatformAdmin } from "@/auth/usePlatformAdmin";
import { getHubListing, showInHub } from "@/api/hub";
import { message } from "@/components/hub/HubAppDialogs";

/**
 * The box of a save form, already ticked, when MeteorHub shows this app: its new version is offered
 * too. Null for everyone but platform admins, and for apps MeteorHub does not show.
 */
export function useKeepInHub(
  token: string | null | undefined,
  /** The newest version of the app so far. */
  previousId: string | undefined,
): {
  field: ReactNode;
  /** After the save: what went wrong, or null. The version itself is saved either way. */
  keep: (artifactId: string) => Promise<string | null>;
} {
  const queryClient = useQueryClient();
  const [ticked, setTicked] = useState(true);
  const { data } = useQuery({
    queryKey: ["hub-listing", previousId, token],
    queryFn: () => getHubListing(token!, previousId!),
    enabled: Boolean(previousId) && isPlatformAdmin(token),
    retry: false,
  });
  const offered = data && !data.helper && data.offered_version ? data : null;
  return {
    field: offered && (
      <label className="flex items-center gap-2 text-sm">
        <input
          type="checkbox"
          checked={ticked}
          onChange={(event) => setTicked(event.target.checked)}
        />
        Show this version in MeteorHub, instead of {offered.offered_version}
      </label>
    ),
    keep: async (artifactId) => {
      if (!offered || !ticked) return null;
      try {
        await showInHub(token!, artifactId, offered);
        await queryClient.invalidateQueries({ queryKey: ["hub-listing"] });
        await queryClient.invalidateQueries({ queryKey: ["hub-apps"] });
        return null;
      } catch (error) {
        return `The version is saved, but MeteorHub still shows ${offered.offered_version}: ${message(error, "try again on this page.")}`;
      }
    },
  };
}
