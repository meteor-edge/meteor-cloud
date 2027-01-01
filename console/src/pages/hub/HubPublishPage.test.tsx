// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { draftHubApp, getHubAppFiles, publishHubAppFiles } from "@/api/hub";
import { ApiError } from "@/api/http";
import { HubPublishPage } from "@/pages/hub/HubPublishPage";

vi.mock("@/auth/AuthContext", () => ({ useAuth: () => ({ token: "test-token" }) }));
vi.mock("@/api/hub", () => ({
  downloadHubApp: vi.fn(),
  draftHubApp: vi.fn(),
  getHubAppFiles: vi.fn(),
  publishHubAppFiles: vi.fn(),
}));

const TOML =
  'slug = "home-assistant"\ntitle = "Home Assistant"\nversion = "2026.12.3-4"\n\n[[stack.services]]\nimage = "ha:1"\n';

function renderAt(path: string) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route
            path="/organizations/:organizationId/hub/publish/new"
            element={<HubPublishPage />}
          />
          <Route
            path="/organizations/:organizationId/hub/:slug/edit"
            element={<HubPublishPage />}
          />
          <Route path="/organizations/:organizationId/hub/:slug" element={<p>App page</p>} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

const sentToml = () =>
  vi.mocked(publishHubAppFiles).mock.calls[0][1].find((file) => file.path === "app.toml")?.text;

describe("HubPublishPage", () => {
  beforeEach(() => vi.clearAllMocks());
  afterEach(cleanup);

  it("publishes an edited built-in app as its next version", async () => {
    vi.mocked(getHubAppFiles).mockResolvedValue({
      slug: "home-assistant",
      version: "2026.12.3-4",
      builtin: true,
      files: [
        { path: "app.toml", text: TOML },
        { path: "files/start.sh", text: "echo one" },
        { path: "logo.png", base64: "AAE=" },
      ],
    });
    vi.mocked(publishHubAppFiles).mockResolvedValue({ slug: "home-assistant" } as never);
    renderAt("/organizations/org-1/hub/home-assistant/edit");

    expect(await screen.findByLabelText("Version")).toHaveProperty("value", "2026.12.3-4-1");
    fireEvent.change(screen.getByLabelText("Container image"), { target: { value: "ha:2" } });
    fireEvent.click(screen.getByRole("button", { name: "logo.png" }));
    expect(screen.getByText(/Not a text file/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "files/start.sh" }));
    fireEvent.change(screen.getByLabelText("Content of files/start.sh"), {
      target: { value: "echo two" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Publish" }));

    expect(await screen.findByText("App page")).toBeTruthy();
    expect(sentToml()).toBe(TOML.replace("3-4", "3-4-1").replace("ha:1", "ha:2"));
    const sent = vi.mocked(publishHubAppFiles).mock.calls[0][1];
    expect(sent).toContainEqual({ path: "files/start.sh", text: "echo two" });
    expect(sent).toContainEqual({ path: "logo.png", base64: "AAE=" });
  });

  it("turns the form into files, and keeps them when publishing is refused", async () => {
    vi.mocked(draftHubApp).mockResolvedValue({
      slug: "web",
      version: "1.29-1",
      builtin: false,
      files: [{ path: "app.toml", text: 'title = "Web"\nversion = "1.29-1"\n' }],
    });
    vi.mocked(publishHubAppFiles).mockRejectedValue(
      new ApiError(422, "hub_app_invalid", "web: one; web: two"),
    );
    renderAt("/organizations/org-1/hub/publish/new");
    const fill = (label: string, value: string) =>
      fireEvent.change(screen.getByLabelText(label), { target: { value } });
    fill("Name", "Web");
    fill("Container image", "nginx:1.29");
    fill("Summary", "A page for the shop.");
    fill("Website", "https://example.com");
    fill("Port in the container", "80");
    fill("Folders to keep", "/data\n\n/etc/app ");
    fill("Settings", "TZ=UTC\nURL=http://x?a=b");
    fireEvent.click(screen.getByRole("button", { name: "Continue" }));

    expect(await screen.findByLabelText("Version")).toHaveProperty("value", "1.29-1");
    expect(vi.mocked(draftHubApp).mock.calls[0][1]).toMatchObject({
      web_port: 80,
      architectures: ["arm64", "amd64"],
      device_port: null,
      memory_mb: 256,
      data_folders: ["/data", "/etc/app"],
      environment: [
        { name: "TZ", value: "UTC" },
        { name: "URL", value: "http://x?a=b" },
      ],
    });
    fireEvent.click(screen.getByRole("button", { name: "Publish" }));
    await waitFor(() => expect(screen.getByRole("alert").textContent).toBe("web: one\nweb: two"));
    expect(screen.getByLabelText("Name")).toHaveProperty("value", "Web");
  });
});
