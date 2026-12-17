/**
 * What a device says it cannot do (capabilities.unsupported, contracts/device-agent-v1.md)
 * and which board family it detected (capabilities.board).
 *
 * `null` means unknown: the agent is older and does not report it. Unknown is never shown
 * as "unsupported"; the console asks to update the agent instead.
 */

type DeviceLike = { metadata?: { capabilities?: unknown } | null } | undefined;

function capabilities(device: DeviceLike): Record<string, unknown> | null {
  const caps = device?.metadata?.capabilities;
  return caps && typeof caps === "object" && !Array.isArray(caps)
    ? (caps as Record<string, unknown>)
    : null;
}

/** feature -> reason the device cannot use it; null when the agent does not report it. */
export function deviceUnsupported(device: DeviceLike): Record<string, string> | null {
  const value = capabilities(device)?.unsupported;
  if (!value || typeof value !== "object" || Array.isArray(value)) return null;
  const out: Record<string, string> = {};
  for (const [feature, reason] of Object.entries(value as Record<string, unknown>)) {
    if (typeof reason === "string" && reason) out[feature] = reason;
  }
  return out;
}

/** The board family the agent detected, or null. */
export function deviceBoard(device: DeviceLike): string | null {
  const board = capabilities(device)?.board;
  return typeof board === "string" && board ? board : null;
}

/** A runtime boolean the agent reports (docker, ssh, ...): true, false, or null when unknown. */
export function deviceHas(device: DeviceLike, tool: string): boolean | null {
  const value = capabilities(device)?.[tool];
  return typeof value === "boolean" ? value : null;
}

export const UPDATE_AGENT_HINT = "Update the agent to see what this device supports.";
