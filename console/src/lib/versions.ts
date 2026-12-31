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
