import type { DeviceType } from "@/api/fleet";
import { DeviceTypeIcon } from "@/components/fleet/DeviceTypeIcon";
import { familyLabel } from "@/lib/deviceFamilies";
import { UnsupportedNote } from "@/components/fleet/UnsupportedNote";
import { UPDATE_AGENT_HINT, deviceBoard, deviceUnsupported } from "@/lib/deviceSupport";

type DeviceLike = { metadata?: { capabilities?: unknown } | null };

/** Feature names the agent reports in capabilities.unsupported, as people say them. */
const FEATURE_LABELS: Record<string, string> = {
  temperature: "Temperature",
  gpu: "GPU readings",
  os_updates: "Full OS updates",
  wifi: "Wi-Fi",
};

/**
 * The device's board: the type's icon, the family, and whether the board is tested.
 * Lists what the device said it cannot do, with its reasons.
 */
export function DeviceBoard({
  device,
  deviceType,
}: {
  device: DeviceLike;
  deviceType: DeviceType | undefined;
}) {
  const board = deviceBoard(device);
  const family = deviceType?.family ?? board;
  const unsupported = deviceUnsupported(device);
  const untested =
    deviceType?.metadata?.support === "untested" || (!deviceType && (board === "other" || !board));
  const missing = Object.entries(unsupported ?? {});

  return (
    <div className="space-y-2 rounded-lg border border-border bg-card p-6 shadow-glow">
      <p className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">Board</p>
      <div className="flex items-center gap-3">
        <DeviceTypeIcon family={family} badge={deviceType?.badge} />
        <div>
          <p className="text-sm font-medium">{deviceType?.name ?? familyLabel(family)}</p>
          <p className="text-xs text-muted-foreground">
            {family ? familyLabel(family) : "Unknown family"}
            {untested ? " · Not tested on this board yet" : ""}
          </p>
        </div>
      </div>
      {unsupported === null ? (
        <UnsupportedNote>{UPDATE_AGENT_HINT}</UnsupportedNote>
      ) : (
        missing.map(([feature, reason]) => (
          <UnsupportedNote key={feature} reason={reason}>
            {(Object.hasOwn(FEATURE_LABELS, feature) ? FEATURE_LABELS[feature] : null) ?? feature.replace(/_/g, " ")}: not available on this device.
          </UnsupportedNote>
        ))
      )}
    </div>
  );
}
