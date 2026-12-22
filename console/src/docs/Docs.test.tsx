import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";

import anchors from "./anchors.json";
import { DOC_PAGES, findDoc, resolveRelative, searchDocs } from "./content";
import DocsPage from "./DocsPage";
import { docsHref, renderDoc } from "./render";

function renderDocs(path = "/docs") {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <Routes>
        <Route path="docs/*" element={<DocsPage />} />
      </Routes>
    </MemoryRouter>,
  );
}

describe("docs content", () => {
  it("bundles the repository's docs, start page first", () => {
    expect(DOC_PAGES.length).toBeGreaterThan(20);
    expect(DOC_PAGES[0].path).toBe("README.md");
    expect(findDoc("")?.path).toBe("README.md");
    expect(findDoc("fleet/artifacts.md")?.title).toBe("Artifacts");
    expect(findDoc("nope.md")).toBeUndefined();
  });

  it("resolves links between pages and out of docs/", () => {
    expect(resolveRelative("fleet/artifacts.md", "deployments.md")).toBe("fleet/deployments.md");
    expect(resolveRelative("fleet/artifacts.md", "../concepts.md")).toBe("concepts.md");
    expect(resolveRelative("README.md", "../contracts/x.md")).toBe("../contracts/x.md");
    expect(docsHref("fleet/artifacts.md", "deployments.md#deploy-again")).toEqual({
      href: "/docs/fleet/deployments.md#deploy-again",
      internal: true,
    });
    expect(docsHref("README.md", "../contracts/mqtt-http.md").href).toBe(
      "https://github.com/meteor-edge/meteor-cloud/blob/master/contracts/mqtt-http.md",
    );
    expect(docsHref("README.md", "https://example.com").internal).toBe(false);
  });

  // The AI assistant links to headings (app/assistant/docs_index.py): both sides read this file.
  it.each(Object.entries(anchors))("gives %s the id the assistant links to", (heading, id) => {
    expect(renderDoc("README.md", `## ${heading}`)).toContain(`<h2 id="${id}">`);
  });

  it("gives headings ids that links can point to", () => {
    const html = renderDoc(
      "README.md",
      "# Title\n\n## Kind, source and spec\n\n## Kind, source and spec",
    );
    expect(html).toContain('id="kind-source-and-spec"');
    expect(html).toContain('id="kind-source-and-spec-1"');
  });

  it("finds pages by every word, title matches first", () => {
    const hits = searchDocs("artifacts prune");
    expect(hits.length).toBeGreaterThan(0);
    expect(hits[0].page.path).toBe("fleet/artifacts.md");
    expect(searchDocs("zzqx-no-such-word")).toEqual([]);
  });
});

describe("DocsPage", () => {
  it("opens the start page and moves between pages", async () => {
    const user = userEvent.setup();
    renderDocs();
    const article = document.querySelector("article")!;
    expect(within(article).getByRole("heading", { level: 1 })).toBeInTheDocument();

    const nav = screen.getByRole("navigation", { name: "Docs pages" });
    expect(within(nav).getByRole("link", { name: findDoc("")!.title })).toHaveAttribute(
      "aria-current",
      "page",
    );
    await user.click(within(nav).getByRole("link", { name: "Artifacts" }));
    expect(
      within(document.querySelector("article")!).getByRole("heading", {
        level: 1,
        name: /Artifacts/,
      }),
    ).toBeInTheDocument();
  });

  it("follows links inside a page without leaving the app", async () => {
    const user = userEvent.setup();
    renderDocs("/docs/fleet/artifacts.md");
    const article = document.querySelector("article")!;
    const link = within(article).getAllByRole("link", { name: "Deploy" })[0];
    expect(link).toHaveAttribute("href", "/docs/fleet/deployments.md");
    await user.click(link);
    expect(
      within(document.querySelector("article")!).getByRole("heading", { level: 1, name: /Deploy/ }),
    ).toBeInTheDocument();
  });

  it("searches and opens a result", async () => {
    const user = userEvent.setup();
    renderDocs();
    await user.type(screen.getByRole("searchbox", { name: "Search docs" }), "prune");
    const results = screen.getByRole("region", { name: "Search results" });
    await user.click(within(results).getByRole("link", { name: "Artifacts" }));
    expect(screen.queryByRole("region", { name: "Search results" })).not.toBeInTheDocument();
    expect(screen.getByRole("searchbox", { name: "Search docs" })).toHaveValue("");
    expect(
      within(document.querySelector("article")!).getByRole("heading", {
        level: 1,
        name: /Artifacts/,
      }),
    ).toBeInTheDocument();
  });

  it("shows only a way back, no console menus, and goes home from a docs tab of its own", async () => {
    const user = userEvent.setup();
    render(
      <MemoryRouter initialEntries={["/docs"]}>
        <Routes>
          <Route path="docs/*" element={<DocsPage />} />
          <Route index element={<p>Console home</p>} />
        </Routes>
      </MemoryRouter>,
    );
    expect(screen.queryByRole("navigation", { name: /main/i })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Back to console" }));
    expect(screen.getByText("Console home")).toBeInTheDocument();
  });

  it("says when a page does not exist", () => {
    renderDocs("/docs/missing.md");
    expect(screen.getByRole("heading", { name: "Page not found" })).toBeInTheDocument();
  });
});
