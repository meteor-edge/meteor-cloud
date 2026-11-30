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

type OsDevice = {
  agent_version?: string | null;
  metadata?: { capabilities?: unknown } | null;
};

/** The device's capabilities.os object, or null. */
function osCaps(device: OsDevice | undefined): Record<string, unknown> | null {
  const caps = device?.metadata?.capabilities;
  if (!caps || typeof caps !== "object" || Array.isArray(caps)) return null;
  const os = (caps as Record<string, unknown>).os;
  return os && typeof os === "object" && !Array.isArray(os)
    ? (os as Record<string, unknown>)
    : null;
}

/** (major, minor, patch) of an x.y.z version, a suffix ignored; null otherwise (as the server's version_tuple). */
export function versionTuple(version: string | null | undefined): [number, number, number] | null {
  const match = /^(\d+)\.(\d+)\.(\d+)/.exec(String(version ?? "").replace(/^v/, ""));
  return match ? [Number(match[1]), Number(match[2]), Number(match[3])] : null;
}

function olderThan(a: [number, number, number], b: [number, number, number]): boolean {
  for (let i = 0; i < 3; i++) {
    if (a[i] !== b[i]) return a[i] < b[i];
  }
  return false;
}

const BUSY_PHASES = new Set(["installing", "rebooting", "verifying", "rolling_back"]);

/**
 * Whether the server will skip this device for an OS release, with the checks of its
 * os_mismatch in the same order: no A/B image (strict: a device that never said is
 * skipped), another engine, a board not in compatible_device_types, an agent older than
 * min_agent_version (or one that cannot be read), another OS update in progress.
 */
export function skipsOsRelease(
  device: OsDevice | undefined,
  spec: Record<string, unknown> | null | undefined,
): boolean {
  const os = osCaps(device);
  const engine = deviceOsEngine(device);
  if (os === null || engine === null) return true;
  if (engine !== (typeof spec?.engine === "string" ? spec.engine : "mender")) return true;
  const types = Array.isArray(spec?.compatible_device_types) ? spec.compatible_device_types : [];
  if (types.length > 0 && !types.includes(os.device_type)) return true;
  const needed = versionTuple(
    typeof spec?.min_agent_version === "string" ? spec.min_agent_version : null,
  );
  if (needed !== null) {
    const have = versionTuple(device?.agent_version);
    if (have === null || olderThan(have, needed)) return true;
  }
  return typeof os.phase === "string" && BUSY_PHASES.has(os.phase);
}

const ENGINE_NAMES: Record<string, string> = { mender: "Mender", kairos: "Kairos" };

/**
 * The device overview's "Full OS updates" text: whether the device runs an A/B OS image
 * (capabilities.os_updates / capabilities.os), with its engine, board, running OS and any
 * OS update in progress.
 */
export function osUpdateSupport(device: OsDevice | undefined): string {
  const os = osCaps(device);
  const engine = deviceOsEngine(device);
  if (os && engine) {
    const parts = [`Supported: A/B (${ENGINE_NAMES[engine] ?? engine})`];
    if (typeof os.device_type === "string" && os.device_type) parts.push(`board ${os.device_type}`);
    if (typeof os.booted === "string" && os.booted) {
      const version = typeof os.version === "string" && os.version ? ` (${os.version})` : "";
      parts.push(`runs ${os.booted}${version}`);
    }
    const phase = osPhaseLabel(typeof os.phase === "string" ? os.phase : null);
    if (phase) parts.push(`now ${phase}`);
    else if (os.pending === true) parts.push("a new OS waits for its commit");
    return parts.join(", ");
  }
  const caps = device?.metadata?.capabilities;
  if (caps && typeof caps === "object" && (caps as Record<string, unknown>).os_updates === false) {
    return "Not supported: stock OS image (reflash with an A/B image to receive OS releases)";
  }
  return "Unknown: the agent does not report it (update meteorcli)";
}
