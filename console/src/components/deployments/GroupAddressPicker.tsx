import { useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";

import { suggestHostname } from "@/api/fleet";
import { Input } from "@/components/ui/input";

/** What the Deploy sends as endpoint.hostname: a pattern with {mac}, or null for the suggested addresses. */
export type GroupAddress = { ready: boolean; hostname: string | null };

type Props = {
  token: string;
  organizationId: string;
  appName: string;
  onChange: (value: GroupAddress) => void;
};

const LABEL = /^[a-z0-9]([a-z0-9-]{0,54}[a-z0-9])?$/;
/** What {mac} looks like on a Raspberry Pi: the last three bytes of its MAC. */
const EXAMPLE_MAC = "2b7e0b";

function appLabel(appName: string): string {
  return appName
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "")
    .slice(0, 56)
    .replace(/-+$/, "");
}

/**
 * Public addresses for a Deploy to several devices: one name for the app plus each device's MAC
 * suffix (shop-2b7e0b.acme.example.com), or the suggested <app>.<device>.<org> address per device.
 */
export function GroupAddressPicker({ token, organizationId, appName, onChange }: Props) {
  const [mode, setMode] = useState<"mac" | "suggested">("mac");
  const [edited, setEdited] = useState<string | null>(null);
  const name = (edited ?? appLabel(appName)).trim().toLowerCase();
  const domains = useQuery({
    queryKey: ["hostname-suggestion", organizationId, null, "domains", token],
    queryFn: () => suggestHostname(token, organizationId, null, appName || "app"),
  });
  const domain = domains.data?.custom_domain ?? "";
  const apps = domains.data?.apps_domain ?? "";
  const nameOk = LABEL.test(name);
  const pattern = nameOk && domain ? `${name}-{mac}.${domain}` : null;

  const ready = mode === "suggested" || pattern !== null;
  const hostname = mode === "suggested" ? null : pattern;
  useEffect(() => onChange({ ready, hostname }), [ready, hostname, onChange]);

  return (
    <div className="space-y-2">
      <label className="flex items-start gap-2 text-sm">
        <input
          type="radio"
          className="mt-1"
          checked={mode === "mac"}
          onChange={() => setMode("mac")}
        />
        <span className="min-w-0 flex-1 space-y-1">
          <span className="font-medium">App name + device MAC (recommended)</span>
          <span className="flex flex-wrap items-center gap-1">
            <Input
              aria-label="App name in the address"
              className="h-8 max-w-[10rem] font-mono text-xs"
              placeholder="shop"
              value={edited ?? appLabel(appName)}
              onFocus={() => setMode("mac")}
              onChange={(event) => setEdited(event.target.value)}
            />
            <span className="break-all font-mono text-xs text-muted-foreground">
              -{"{mac}"}.{domain || "…"}
            </span>
          </span>
          {mode === "mac" && !nameOk && (
            <span className="block text-xs text-destructive">
              Use lowercase letters, digits and hyphens (not at the start or end).
            </span>
          )}
          <span className="block text-xs text-muted-foreground">
            Each device gets its own address from the last six hex digits of its MAC, e.g.{" "}
            <code className="break-all">
              {nameOk ? name : "shop"}-{EXAMPLE_MAC}.{domain || "…"}
            </code>
            . The same app runs behind each one, and one certificate covers them all.
          </span>
        </span>
      </label>
      <label className="flex items-start gap-2 text-sm">
        <input
          type="radio"
          className="mt-1"
          checked={mode === "suggested"}
          onChange={() => setMode("suggested")}
        />
        <span className="min-w-0 space-y-1">
          <span className="font-medium">Suggested per device</span>
          <span className="block break-all font-mono text-xs text-muted-foreground">
            {appLabel(appName) || "app"}.&lt;device&gt;.
            {!apps ? "…" : domain !== apps ? domain : `<organization>.${apps}`}
          </span>
        </span>
      </label>
      <p className="text-xs text-muted-foreground">
        Devices that already publish this app keep their address unless you pick a name. Each
        device&apos;s address is listed under What happens above.
      </p>
    </div>
  );
}
