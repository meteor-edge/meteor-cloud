/** A/B OS updates (docs/fleet/os-updates.md): what the console says about a device's OS update. */

const PHASE_LABELS: Record<string, string> = {
  downloading: "downloading the OS image",
  installing: "installing into the spare slot",
  rebooting: "rebooting into the new OS",
  verifying: "checking the new OS",
  rolling_back: "going back to the previous OS",
};

/** "rebooting into the new OS" for a reported phase; null when no OS update runs. */
export function osPhaseLabel(phase: string | null | undefined): string | null {
  if (!phase) return null;
  return PHASE_LABELS[phase] ?? phase.replace(/_/g, " ");
}

/** The A/B OS engine a device reported (capabilities.os.engine), or null for a stock device. */
export function deviceOsEngine(
  device: { metadata?: { capabilities?: unknown } | null } | undefined,
): string | null {
  const caps = device?.metadata?.capabilities;
  if (!caps || typeof caps !== "object" || Array.isArray(caps)) return null;
  const os = (caps as Record<string, unknown>).os;
  if (!os || typeof os !== "object" || Array.isArray(os)) return null;
  const engine = (os as Record<string, unknown>).engine;
  return typeof engine === "string" && engine ? engine : null;
}

/** Whether the server will skip this device for an OS release: strict, a device that never said is skipped. */
export function skipsOsRelease(
  device: { metadata?: { capabilities?: unknown } | null } | undefined,
  spec: Record<string, unknown> | null | undefined,
): boolean {
  const engine = deviceOsEngine(device);
  return engine === null || engine !== (typeof spec?.engine === "string" ? spec.engine : "mender");
}
