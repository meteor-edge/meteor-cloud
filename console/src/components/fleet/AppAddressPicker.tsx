import { useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { Check, Loader2, X } from "lucide-react";

import { checkHostname, suggestHostname } from "@/api/fleet";
import { AddressNameInput } from "@/components/fleet/AddressNameInput";
import { useDebounced } from "@/lib/useDebounced";

type AppAddressPickerProps = {
  token: string;
  organizationId: string;
  deviceId: string;
  /** Fills in the name until the user edits it. Empty: the user types one. */
  appName: string;
  /** The chosen hostname once it is known to be available, otherwise null. */
  onChange: (hostname: string | null) => void;
};

const CHECK_DELAY_MS = 400;

function Status({ state, message }: { state: "checking" | "ok" | "bad"; message: string }) {
  if (state === "checking") {
    return (
      <span className="flex items-center gap-1 text-xs text-muted-foreground">
        <Loader2 className="h-3.5 w-3.5 animate-spin" /> Checking…
      </span>
    );
  }
  return (
    <span
      className={`flex items-center gap-1 text-xs ${state === "ok" ? "text-green-600" : "text-destructive"}`}
    >
      {state === "ok" ? <Check className="h-3.5 w-3.5" /> : <X className="h-3.5 w-3.5" />} {message}
    </span>
  );
}

/**
 * The public address of an app on one device: <name>-<public ID>.<apps domain>. The name starts as
 * the app's name (or the next free one, shop-2) and is checked as the user types.
 */
export function AppAddressPicker({
  token,
  organizationId,
  deviceId,
  appName,
  onChange,
}: AppAddressPickerProps) {
  const [edited, setEdited] = useState<string | null>(null);
  const app = useDebounced(appName, CHECK_DELAY_MS);
  const suggestion = useQuery({
    queryKey: ["hostname-suggestion", organizationId, deviceId, app, token],
    // Without an app name this still gives the public ID and the domain.
    queryFn: () => suggestHostname(token, organizationId, deviceId, app || "app"),
  });
  const publicId = suggestion.data?.device_public_id;
  const suffix = publicId ? `-${publicId}.${suggestion.data?.apps_domain}` : "";

  const suggested = appName ? suggestion.data : undefined;
  const name = edited ?? suggested?.name ?? "";
  const typed = name.trim().toLowerCase();
  const settled = useDebounced(typed, CHECK_DELAY_MS);
  const hostname = edited !== null && settled && suffix ? `${settled}${suffix}` : "";
  const check = useQuery({
    queryKey: ["hostname-check", organizationId, deviceId, hostname, token],
    queryFn: () => checkHostname(token, organizationId, deviceId, hostname),
    enabled: Boolean(hostname),
  });

  const result =
    edited === null
      ? suggested && app === appName
        ? {
            hostname: suggested.hostname,
            available: suggested.available,
            message: suggested.available ? "Available." : "Already in use. Choose a name.",
          }
        : undefined
      : typed === settled && !check.isFetching
        ? check.data
        : undefined;
  const failed = suggestion.isError || (edited !== null && check.isError);
  const chosen = typed && !failed && result?.available ? result.hostname : null;
  useEffect(() => onChange(chosen), [chosen, onChange]);

  return (
    <div className="space-y-1">
      <AddressNameInput value={name} onChange={setEdited} suffix={suffix || "…"} />
      {failed ? (
        <Status state="bad" message="Could not check the address. Try again." />
      ) : (
        typed && (
          <Status
            state={!result ? "checking" : result.available ? "ok" : "bad"}
            message={result?.message ?? ""}
          />
        )
      )}
    </div>
  );
}
