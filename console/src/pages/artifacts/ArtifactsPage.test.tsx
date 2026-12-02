import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { listArtifactPackages, listDeviceTypes } from "@/api/fleet";
import { ApiError } from "@/api/http";
import { getOrganization } from "@/api/organizations";
import { ArtifactsPage } from "@/pages/artifacts/ArtifactsPage";

vi.mock("@/auth/AuthContext", () => ({ useAuth: () => ({ token: "t" }) }));
vi.mock("@/api/organizations", () => ({ getOrganization: vi.fn() }));
vi.mock("@/api/fleet", async () => {
  const actual = await vi.importActual<typeof import("@/api/fleet")>("@/api/fleet");
  return { ...actual, listArtifactPackages: vi.fn(), listDeviceTypes: vi.fn() };
});

function renderPage(path = "/organizations/org-1/artifacts") {
  render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path="/organizations/:organizationId/artifacts" element={<ArtifactsPage />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  vi.mocked(getOrganization).mockResolvedValue({ current_user_role: "owner" } as never);
  vi.mocked(listDeviceTypes).mockResolvedValue([]);
  vi.mocked(listArtifactPackages).mockResolvedValue({
    items: [],
    total: 0,
    page: 1,
    page_size: 20,
  } as never);
});

describe("ArtifactsPage", () => {
  it("says when the artifacts could not be loaded instead of showing none", async () => {
    vi.mocked(listArtifactPackages).mockRejectedValue(
      new ApiError(500, "internal_error", "Something went wrong."),
    );
    renderPage();
    expect(
      await screen.findByText("Could not load artifacts: Something went wrong."),
    ).toBeInTheDocument();
    expect(screen.queryByText("No artifacts found.")).not.toBeInTheDocument();
  });

  it("offers each kind's own way to add it, and nothing on All artifacts", async () => {
    renderPage();
    await screen.findByText("No artifacts found.");
    expect(screen.queryByRole("link", { name: "New stack" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Upload/ })).not.toBeInTheDocument();
  });

  it.each([
    ["docker_compose", "link", "New stack"],
    ["docker", "link", "Registry images"],
    ["systemd", "button", "Upload systemd unit"],
    ["os_image", "button", "Upload OS image"],
  ] as const)("the %s tab offers %s %s", async (kind, role, name) => {
    renderPage(`/organizations/org-1/artifacts?kind=${kind}`);
    expect(await screen.findByRole(role, { name })).toBeInTheDocument();
  });
});
