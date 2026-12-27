import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { deleteArtifactAllVersions, listArtifactPackages, listDeviceTypes } from "@/api/fleet";
import { ApiError } from "@/api/http";
import { getOrganization } from "@/api/organizations";
import { ArtifactsPage } from "@/pages/artifacts/ArtifactsPage";

vi.mock("@/auth/AuthContext", () => ({ useAuth: () => ({ token: "t" }) }));
vi.mock("@/api/organizations", () => ({ getOrganization: vi.fn() }));
vi.mock("@/api/fleet", async () => {
  const actual = await vi.importActual<typeof import("@/api/fleet")>("@/api/fleet");
  return {
    ...actual,
    deleteArtifactAllVersions: vi.fn(),
    listArtifactPackages: vi.fn(),
    listDeviceTypes: vi.fn(),
  };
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

const NGINX = {
  kind: "docker",
  name: "nginx",
  version_count: 3,
  all_version_count: 3,
  device_count: 0,
  latest: {
    id: "a-3",
    name: "nginx",
    version: "1.27",
    source: "registry_image",
    created_at: "2026-12-01T10:00:00Z",
  },
};

beforeEach(() => {
  vi.mocked(deleteArtifactAllVersions).mockReset();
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

  it("offers New app on All artifacts, and no upload there", async () => {
    renderPage();
    await screen.findByText("No artifacts found.");
    expect(await screen.findByRole("link", { name: "New app" })).toHaveAttribute(
      "href",
      "/organizations/org-1/artifacts/new",
    );
    expect(screen.queryByRole("button", { name: /Upload/ })).not.toBeInTheDocument();
  });

  it.each([
    ["docker_compose", "link", "New app"],
    ["docker", "link", "New app"],
    ["docker", "link", "Registry images"],
    ["systemd", "button", "Upload systemd unit"],
    ["os_image", "button", "Upload OS image"],
  ] as const)("the %s tab offers %s %s", async (kind, role, name) => {
    renderPage(`/organizations/org-1/artifacts?kind=${kind}`);
    expect(await screen.findByRole(role, { name })).toBeInTheDocument();
  });
});

describe("deleting an artifact from its row", () => {
  beforeEach(() => {
    vi.mocked(listArtifactPackages).mockResolvedValue({
      items: [NGINX],
      total: 1,
      page: 1,
      page_size: 20,
    } as never);
  });

  it("deletes every version after a confirmation", async () => {
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(true);
    vi.mocked(deleteArtifactAllVersions).mockResolvedValue();
    const user = userEvent.setup();
    renderPage();
    await user.click(await screen.findByRole("button", { name: "Delete nginx" }));
    expect(confirm.mock.calls[0][0]).toContain("Delete nginx and all 3 versions?");
    expect(confirm.mock.calls[0][0]).toContain("The images stay in the registry");
    await waitFor(() =>
      expect(deleteArtifactAllVersions).toHaveBeenCalledWith("t", "org-1", "a-3", 3),
    );
    confirm.mockRestore();
  });

  it("counts every version a delete removes, also under a device type filter", async () => {
    vi.mocked(listArtifactPackages).mockResolvedValue({
      items: [{ ...NGINX, version_count: 1, all_version_count: 3 }],
      total: 1,
      page: 1,
      page_size: 20,
    } as never);
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
    const user = userEvent.setup();
    renderPage();
    await user.click(await screen.findByRole("button", { name: "Delete nginx" }));
    expect(confirm.mock.calls[0][0]).toContain("Delete nginx and all 3 versions?");
    confirm.mockRestore();
  });

  it("makes a stack's next version in the stack builder, not by an upload", async () => {
    const file = { source: "file", created_at: "2026-12-01T10:00:00Z" };
    vi.mocked(listArtifactPackages).mockResolvedValue({
      items: [
        {
          kind: "docker_compose",
          name: "shop",
          version_count: 2,
          all_version_count: 2,
          device_count: 0,
          latest: { ...file, id: "s-2", name: "shop", version: "2", spec: { services: [] } },
        },
        {
          kind: "docker_compose",
          name: "legacy",
          version_count: 1,
          all_version_count: 1,
          device_count: 0,
          latest: {
            ...file,
            id: "l-1",
            name: "legacy",
            version: "1",
            spec: { project_name: "legacy" },
          },
        },
      ],
      total: 2,
      page: 1,
      page_size: 20,
    } as never);
    renderPage();
    expect(
      await screen.findByRole("link", { name: "New version of shop in the app editor" }),
    ).toHaveAttribute("href", "/organizations/org-1/artifacts/stacks/new?from=s-2");
    // A Compose file uploaded before stacks is imported into a new stack.
    expect(
      screen.getByRole("link", { name: "New version of legacy in the app editor" }),
    ).toHaveAttribute("href", "/organizations/org-1/artifacts/stacks/new?import=l-1");
    expect(screen.queryByRole("button", { name: /Upload new version/ })).not.toBeInTheDocument();
  });

  it("does nothing when not confirmed, and shows why the server refused", async () => {
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
    const user = userEvent.setup();
    renderPage();
    await user.click(await screen.findByRole("button", { name: "Delete nginx" }));
    expect(deleteArtifactAllVersions).not.toHaveBeenCalled();

    confirm.mockReturnValue(true);
    vi.mocked(deleteArtifactAllVersions).mockRejectedValue(
      new ApiError(409, "artifact_in_use", "nginx has deployed versions (1.27)."),
    );
    await user.click(screen.getByRole("button", { name: "Delete nginx" }));
    expect(await screen.findByText("nginx has deployed versions (1.27).")).toBeInTheDocument();
    confirm.mockRestore();
  });

  it("is not offered to viewers", async () => {
    vi.mocked(getOrganization).mockResolvedValue({ current_user_role: "viewer" } as never);
    renderPage();
    await screen.findByText("nginx");
    expect(screen.queryByRole("button", { name: "Delete nginx" })).not.toBeInTheDocument();
  });
});
