import { Marked, type Tokens } from "marked";

import { findDoc, resolveRelative } from "./content";

const REPO_BLOB = "https://github.com/meteor-edge/meteor-cloud/blob/master/";

/** GitHub-style heading ids, so links like `page.md#some-heading` work. */
export function slugify(text: string): string {
  let str = text.toLowerCase();
  let previous: string;
  do {
    previous = str;
    str = str.replace(/<[^>]+>/g, "");
  } while (str !== previous);

  return str
    .replace(/[^\p{L}\p{N}\s-]/gu, "")
    .trim()
    .replace(/\s/g, "-");
}

/**
 * Where a link in a docs page points: another docs page (`/docs/…`), a file elsewhere in
 * the repository (GitHub), or unchanged (absolute URLs, `#anchors`, `mailto:`).
 */
export function docsHref(fromPage: string, href: string): { href: string; internal: boolean } {
  if (/^[a-z][a-z0-9+.-]*:/i.test(href) || href.startsWith("#") || href.startsWith("//")) {
    return { href, internal: false };
  }
  const [target, hash] = href.split("#", 2);
  const resolved = resolveRelative(fromPage, target);
  const anchor = hash ? `#${hash}` : "";
  if (!resolved.startsWith("../")) {
    const page = findDoc(resolved);
    if (page) return { href: `/docs/${page.path}${anchor}`, internal: true };
  }
  const repoPath = resolveRelative(`docs/${fromPage}`, target);
  return { href: `${REPO_BLOB}${repoPath.replace(/^(\.\.\/)+/, "")}${anchor}`, internal: false };
}

/** Markdown to HTML for one docs page. The docs are this repository's own files. */
export function renderDoc(fromPage: string, markdown: string): string {
  const seen = new Map<string, number>();
  const marked = new Marked({ gfm: true });
  marked.use({
    renderer: {
      heading({ tokens, depth }: Tokens.Heading) {
        const html = this.parser.parseInline(tokens);
        const base = slugify(html) || "section";
        const count = seen.get(base) ?? 0;
        seen.set(base, count + 1);
        const id = count ? `${base}-${count}` : base;
        return `<h${depth} id="${id}"><a class="docs-anchor" href="#${id}" aria-hidden="true">#</a>${html}</h${depth}>\n`;
      },
      link({ href, title, tokens }: Tokens.Link) {
        const text = this.parser.parseInline(tokens);
        const target = docsHref(fromPage, href);
        const external = !target.internal && !target.href.startsWith("#");
        const titleAttr = title ? ` title="${title.replace(/"/g, "&quot;")}"` : "";
        const rel = external ? ' target="_blank" rel="noreferrer"' : "";
        return `<a href="${target.href.replace(/"/g, "%22")}"${titleAttr}${rel}>${text}</a>`;
      },
    },
  });
  return marked.parse(markdown, { async: false });
}
