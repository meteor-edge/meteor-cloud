import type { Device } from "@/api/fleet";

type DeviceLocalNamesPanelProps = {
  device: Pick<Device, "local_ip" | "local_name" | "lan_dns_name">;
};

function Name({
  label,
  value,
  hint,
}: {
  label: string;
  value: string | null | undefined;
  hint: string;
}) {
  return (
    <div>
      <p className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">{label}</p>
      <p className="mt-1 select-all font-mono text-sm">{value || "—"}</p>
      <p className="mt-1 text-xs text-muted-foreground">{hint}</p>
    </div>
  );
}

/** The names sensors and phones on the device's own network use instead of its changing IP. */
export function DeviceLocalNamesPanel({ device }: DeviceLocalNamesPanelProps) {
  return (
    <div className="grid gap-4 sm:grid-cols-3">
      <Name
        label="Local name"
        value={device.local_name}
        hint="Answered by the device itself on its network (mDNS), whatever IP it has."
      />
      <Name
        label="Lookup name"
        value={device.lan_dns_name}
        hint={
          device.lan_dns_name
            ? "Public DNS name that answers with the device's LAN address, for sensors without .local support."
            : "Off on this server (LAN_DNS_ZONE is not set)."
        }
      />
      <Name
        label="Local IP"
        value={device.local_ip}
        hint="Changes when the router hands out another address."
      />
    </div>
  );
}
