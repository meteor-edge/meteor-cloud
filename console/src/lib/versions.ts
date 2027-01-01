/** ``2.5.13-1+62fac28a43`` → ``2.5.13-1``: the build part after ``+`` is noise in a list. */
export function shortVersion(version: string): string {
  const plus = version.indexOf("+");
  return plus > 0 ? version.slice(0, plus) : version;
}

/** ``2.0`` → ``v2.0``, without doubling a ``v`` the version already has. */
export function versionLabel(version: string): string {
  const short = shortVersion(version);
  return /^v\d/.test(short) ? short : `v${short}`;
}

/**
 * True when ``installed`` is ``latest`` or newer (``X.Y.Z``, ``v`` and ``+build`` ignored).
 * A pre-release such as ``0.5.22-dev.1`` is older than ``0.5.22``. False when either is unreadable.
 */
export function isAtLeast(installed: string, latest: string): boolean {
  const parse = (value: string) => {
    const match = /^v?(\d+)\.(\d+)\.(\d+)(-[^+]*)?/.exec(shortVersion(value.trim()));
    return match ? { core: match.slice(1, 4).map(Number), pre: Boolean(match[4]) } : null;
  };
  const a = parse(installed);
  const b = parse(latest);
  if (!a || !b) return false;
  for (let i = 0; i < 3; i += 1) {
    if (a.core[i] !== b.core[i]) return a.core[i] > b.core[i];
  }
  return !a.pre || b.pre;
}
