/**
 * Product docs. By default the console's own /docs page, which shows the repository's
 * docs/ folder; VITE_DOCS_BASE_URL can point at another site instead.
 */
export function resolveDocsBaseUrl(): string {
  const configured = import.meta.env.VITE_DOCS_BASE_URL || "/docs";
  return configured.replace(/\/$/, "");
}
