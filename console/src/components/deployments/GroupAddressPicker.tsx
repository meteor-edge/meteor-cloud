import { useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";

import { suggestHostname } from "@/api/fleet";
import { AddressNameInput } from "@/components/fleet/AddressNameInput";

/** The server's limit; checked here too, because the Deploy has no per-device check while typing. */
const MAX_NAME = 50;
const NAME = /^[a-z0-9]([a-z0-9-]*[a-z0-9])?$/;

/** What the Deploy sends as endpoint.hostname: a pattern with {public_id}, or null for the app's own name. */
export type GroupAddress = { ready: boolean; hostname: string | null };

type Props = {
  token: string;
  organizationId: string;
  appName: string;
  onChange: (value: GroupAddress) => void;
};

/**
 * Public addresses for a Deploy to several devices: one name, and each device adds its own public ID
 * (shop-k7m2x.example.com).
 */
export function GroupAddressPicker({ token, organizationId, appName, onChange }: Props) {
  const [edited, setEdited] = useState<string | null>(null);
  const suggestion = useQuery({
    queryKey: ["hostname-suggestion", organizationId, null, appName, token],
    queryFn: () => suggestHostname(token, organizationId, null, appName),
  }).data;
  const domain = suggestion?.apps_domain;
  const name = edited ?? suggestion?.name ?? "";
  const typed = name.trim().toLowerCase();

  // The app's own name is left to the server: devices that already publish the app keep their
  // address, and the others get <app>-<public ID> (or the next free number).
  const own = edited === null || typed === suggestion?.name;
  const nameOk = own || (typed.length <= MAX_NAME && NAME.test(typed));
  const ready = own || (nameOk && Boolean(domain));
  const hostname = own || !ready ? null : `${typed}-{public_id}.${domain}`;
  useEffect(() => onChange({ ready, hostname }), [ready, hostname, onChange]);

  return (
    <div className="space-y-1">
      <AddressNameInput
        value={name}
        onChange={setEdited}
        suffix={`-<public ID>.${domain ?? "…"}`}
      />
      {!nameOk && (
        <p className="text-xs text-destructive">
          Use lowercase letters, digits and hyphens (not at the start or end), at most {MAX_NAME}.
        </p>
      )}
      <p className="text-xs text-muted-foreground">
        Each device gets its own address, listed under What happens above.{" "}
        {own
          ? "Devices that already publish this app keep their address."
          : "Devices that already publish this app move to this name."}
      </p>
    </div>
  );
}
