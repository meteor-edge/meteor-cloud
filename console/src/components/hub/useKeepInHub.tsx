import { useState, type ReactNode } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";

import { isPlatformAdmin } from "@/auth/usePlatformAdmin";
import { ApiError } from "@/api/http";
import { getHubListing, showInHub, type HubListing } from "@/api/hub";
import { message } from "@/components/hub/HubAppDialogs";

/** The listing when MeteorHub offers a version of the app that can be replaced. */
function offeredOf(listing: HubListing | undefined): HubListing | null {
  return listing && !listing.helper && listing.offered_version ? listing : null;
}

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
  const asked = Boolean(previousId) && isPlatformAdmin(token);
  const listing = {
    queryKey: ["hub-listing", previousId, token],
    queryFn: () => getHubListing(token!, previousId!),
    retry: false,
  };
  const { data } = useQuery({ ...listing, enabled: asked });
  const offered = offeredOf(data);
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
      if (!asked || !ticked) return null;
      if (!data) {
        // Saved before the box was there: nobody decided, so say what MeteorHub shows.
        try {
          const late = offeredOf(await queryClient.fetchQuery(listing));
          return late && `The version is saved. MeteorHub still shows ${late.offered_version}.`;
        } catch (error) {
          // Not theirs to show: no member of this organization.
          if (error instanceof ApiError && error.status === 403) return null;
          return `The version is saved, but it is not known whether MeteorHub shows this app: ${message(error, "look at its page.")}`;
        }
      }
      if (!offered) return null;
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
