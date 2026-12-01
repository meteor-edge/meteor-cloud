/**
 * The repository's docs/ folder, bundled at build time. In Docker the folder is the
 * `docs` build context, copied to /docs (see console/Dockerfile); locally it is ../docs.
 * Only this module and the docs page import it, and the page is loaded lazily.
 */
const files = import.meta.glob<string>("../../../docs/**/*.md", {
  query: "?raw",
  import: "default",
  eager: true,
});

export type DocPage = {
  /** Path inside docs/, e.g. "fleet/artifacts.md". */
  path: string;
  title: string;
  markdown: string;
};

export const START_PAGE = "README.md";

function titleOf(path: string, markdown: string): string {
  const heading = /^#\s+(.+)$/m.exec(markdown);
  if (heading) return heading[1].replace(/[`*_]/g, "").trim();
  const name = path.split("/").pop() ?? path;
  return name.replace(/\.md$/, "").replace(/[-_]/g, " ");
}

export const DOC_PAGES: DocPage[] = Object.entries(files)
  .map(([file, markdown]) => {
    const path = file.slice(file.indexOf("/docs/") + "/docs/".length);
    return { path, title: titleOf(path, markdown), markdown };
  })
  .sort((a, b) => {
    // The start page first, then top-level pages, then folders.
    if (a.path === START_PAGE) return -1;
    if (b.path === START_PAGE) return 1;
    const depth = a.path.split("/").length - b.path.split("/").length;
    return depth || a.path.localeCompare(b.path);
  });

const BY_PATH = new Map(DOC_PAGES.map((page) => [page.path, page]));

/** The page for a docs path; a folder means its README.md. */
export function findDoc(path: string): DocPage | undefined {
  const clean = path.replace(/^\/+|\/+$/g, "");
  if (!clean) return BY_PATH.get(START_PAGE);
  return BY_PATH.get(clean) ?? BY_PATH.get(`${clean}/README.md`) ?? BY_PATH.get(`${clean}.md`);
}

/** Resolves a relative link against a docs page path; a leading "../" means it leaves docs/. */
export function resolveRelative(fromPage: string, href: string): string {
  const parts = fromPage.split("/").slice(0, -1);
  let outside = 0;
  for (const segment of href.split("/")) {
    if (segment === "" || segment === ".") continue;
    if (segment !== "..") parts.push(segment);
    else if (parts.length) parts.pop();
    else outside += 1;
  }
  return "../".repeat(outside) + parts.join("/");
}

export type SearchHit = { page: DocPage; snippet: string; score: number };

/** Plain-text search over titles and text: every word must appear; title matches rank first. */
export function searchDocs(query: string, limit = 25): SearchHit[] {
  const words = query.toLowerCase().split(/\s+/).filter(Boolean);
  if (words.length === 0) return [];
  const hits: SearchHit[] = [];
  for (const page of DOC_PAGES) {
    const title = page.title.toLowerCase();
    const text = page.markdown.toLowerCase();
    if (!words.every((word) => title.includes(word) || text.includes(word))) continue;
    let score = 0;
    for (const word of words) {
      if (title.includes(word)) score += 50;
      score += Math.min(text.split(word).length - 1, 20);
    }
    const at = Math.max(text.indexOf(words[0]), 0);
    const start = Math.max(at - 60, 0);
    const snippet = page.markdown
      .slice(start, at + 140)
      .replace(/[#*`|>[\]]/g, "")
      .replace(/\s+/g, " ")
      .trim();
    hits.push({ page, snippet: (start > 0 ? "…" : "") + snippet + "…", score });
  }
  return hits.sort((a, b) => b.score - a.score).slice(0, limit);
}
