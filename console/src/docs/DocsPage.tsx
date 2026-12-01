import { useEffect, useMemo, useRef, useState, type MouseEvent } from "react";
import { Link, useLocation, useNavigate, useParams } from "react-router-dom";
import { ArrowLeft, Search } from "lucide-react";

import { ThemeToggle } from "@/components/ThemeToggle";
import { Input } from "@/components/ui/input";
import { cn } from "@/lib/utils";

import { DOC_PAGES, findDoc, searchDocs, START_PAGE } from "./content";
import { renderDoc } from "./render";

type Group = { folder: string; pages: typeof DOC_PAGES };

function groups(): Group[] {
  const byFolder = new Map<string, typeof DOC_PAGES>();
  for (const page of DOC_PAGES) {
    const folder = page.path.includes("/") ? page.path.slice(0, page.path.lastIndexOf("/")) : "";
    byFolder.set(folder, [...(byFolder.get(folder) ?? []), page]);
  }
  return [...byFolder].map(([folder, pages]) => ({ folder, pages }));
}

/** The product docs (the repository's docs/ folder), with a page list and search. */
export default function DocsPage() {
  const path = useParams()["*"] ?? "";
  const { hash } = useLocation();
  const navigate = useNavigate();
  const page = findDoc(path);
  const [query, setQuery] = useState("");
  const hits = useMemo(() => searchDocs(query), [query]);
  const html = useMemo(() => (page ? renderDoc(page.path, page.markdown) : ""), [page]);
  const nav = useMemo(groups, []);
  const article = useRef<HTMLElement>(null);

  useEffect(() => {
    if (page) document.title = `${page.title} · MeteorCloud docs`;
  }, [page]);

  // A new page starts at its top, or at the heading its link names.
  useEffect(() => {
    const target = hash ? document.getElementById(decodeURIComponent(hash.slice(1))) : null;
    if (target) target.scrollIntoView();
    else window.scrollTo?.(0, 0);
  }, [html, hash]);

  // Links between docs pages stay in the app (no page reload).
  function onArticleClick(event: MouseEvent<HTMLElement>) {
    const anchor = (event.target as HTMLElement).closest("a");
    const href = anchor?.getAttribute("href");
    if (!anchor || !href || anchor.target === "_blank") return;
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.button !== 0) return;
    if (href.startsWith("/docs/") || href.startsWith("#")) {
      event.preventDefault();
      navigate(href.startsWith("#") ? { hash: href } : href);
    }
  }

  // Back to where the reader came from in the console; a docs tab of its own goes home.
  function back() {
    const index = (window.history.state as { idx?: number } | null)?.idx ?? 0;
    if (index > 0) navigate(-1);
    else navigate("/");
  }

  return (
    <div className="min-h-screen bg-background">
      <header className="sticky top-0 z-10 border-b border-border bg-background/95 backdrop-blur">
        <div className="mx-auto flex h-14 max-w-7xl items-center justify-between gap-3 px-4 sm:px-6">
          <button
            type="button"
            onClick={back}
            className="inline-flex items-center gap-2 rounded-md px-2 py-1.5 text-sm font-medium text-nav hover:bg-secondary hover:text-foreground"
          >
            <ArrowLeft className="h-4 w-4" />
            Back to console
          </button>
          <Link to={`/docs/${START_PAGE}`} className="font-semibold">
            MeteorCloud docs
          </Link>
          <ThemeToggle />
        </div>
      </header>
      <div className="mx-auto flex max-w-7xl flex-col gap-6 px-4 py-6 sm:px-6 lg:flex-row">
        <aside className="space-y-4 lg:sticky lg:top-20 lg:max-h-[calc(100vh-6rem)] lg:w-72 lg:shrink-0 lg:overflow-y-auto">
          <div className="relative">
            <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" />
            <Input
              type="search"
              aria-label="Search docs"
              placeholder="Search docs…"
              value={query}
              onChange={(event) => setQuery(event.target.value)}
              className="pl-9"
            />
          </div>
          <nav aria-label="Docs pages" className="space-y-4 text-sm">
            {nav.map((group) => (
              <div key={group.folder || "root"} className="space-y-1">
                {group.folder && (
                  <p className="px-2 text-xs font-semibold uppercase tracking-wide text-muted-foreground">
                    {group.folder}
                  </p>
                )}
                {group.pages.map((item) => (
                  <Link
                    key={item.path}
                    to={`/docs/${item.path}`}
                    onClick={() => setQuery("")}
                    aria-current={item.path === page?.path ? "page" : undefined}
                    className={cn(
                      "block rounded-md px-2 py-1 text-nav hover:bg-secondary hover:text-foreground",
                      item.path === page?.path && "bg-secondary font-medium text-foreground",
                    )}
                  >
                    {item.title}
                  </Link>
                ))}
              </div>
            ))}
          </nav>
        </aside>

        <div className="min-w-0 flex-1">
          {query.trim() ? (
            <section aria-label="Search results" className="space-y-3">
              <h1 className="text-2xl font-semibold">
                {hits.length === 0
                  ? "No pages match"
                  : `${hits.length} page${hits.length === 1 ? "" : "s"}`}{" "}
                for “{query.trim()}”
              </h1>
              <ul className="space-y-3">
                {hits.map((hit) => (
                  <li key={hit.page.path} className="rounded-lg border border-border bg-card p-4">
                    <Link
                      to={`/docs/${hit.page.path}`}
                      onClick={() => setQuery("")}
                      className="font-medium text-link hover:underline"
                    >
                      {hit.page.title}
                    </Link>
                    <p className="text-xs text-muted-foreground">{hit.page.path}</p>
                    <p className="mt-1 text-sm text-muted-foreground">{hit.snippet}</p>
                  </li>
                ))}
              </ul>
            </section>
          ) : page ? (
            <article
              ref={article}
              className="docs-prose rounded-lg border border-border bg-card p-6 shadow-glow"
              onClick={onArticleClick}
              // The docs are this repository's own Markdown files, bundled at build time.
              dangerouslySetInnerHTML={{ __html: html }}
            />
          ) : (
            <div className="space-y-2 rounded-lg border border-border bg-card p-6">
              <h1 className="text-2xl font-semibold">Page not found</h1>
              <p className="text-muted-foreground">
                There is no docs page at <code>{path}</code>.{" "}
                <Link to={`/docs/${START_PAGE}`} className="text-link hover:underline">
                  Start page
                </Link>
              </p>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
