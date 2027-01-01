import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";

import {
  getStackUpdates,
  listArtifactPackages,
  listArtifacts,
  listDeviceTypes,
  saveStack,
} from "@/api/fleet";
import { getOrganization } from "@/api/organizations";
import { ArtifactVersionsPage } from "@/pages/artifacts/ArtifactVersionsPage";

const auth = vi.hoisted(() => ({ token: null as string | null }));
vi.mock("@/auth/AuthContext", () => ({ useAuth: () => auth }));
vi.mock("@/api/fleet", async () => {
  const actual = await vi.importActual<typeof import("@/api/fleet")>("@/api/fleet");
  return {
    ...actual,
    getStackUpdates: vi.fn(),
    listArtifactPackages: vi.fn(),
    listArtifacts: vi.fn(),
    listDeviceTypes: vi.fn(),
    saveStack: vi.fn(),
  };
});
vi.mock("@/api/organizations", () => ({ getOrganization: vi.fn() }));
// Cards with their own requests, not under test here.
vi.mock("@/components/artifacts/AppPageCard", () => ({ AppPageCard: () => null }));
vi.mock("@/components/artifacts/ArtifactAccess", () => ({ ArtifactAccess: () => null }));

it.each(["unknown", "__proto__", "toString"])("says that the kind %s does not exist", (kind) => {
  render(
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter initialEntries={[`/o/org-1/${kind}/camera`]}>
        <Routes>
          <Route path="/o/:organizationId/:kind/:name" element={<ArtifactVersionsPage />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  expect(screen.getByText(`Unknown artifact kind “${kind}”.`)).toBeInTheDocument();
});

describe("stack updates", () => {
  const stack = {
    id: "art-3",
    name: "camera-stack",
    version: "3",
    kind: "docker_compose",
    device_type_ids: [],
    metadata: {},
    spec: { services: [{ name: "web", image: "registry.example.com/acme/web:1.4" }] },
  };

  function renderPage(role: string) {
    auth.token = "t";
    vi.mocked(getOrganization).mockResolvedValue({
      id: "org-1",
      current_user_role: role,
    } as unknown as Awaited<ReturnType<typeof getOrganization>>);
    vi.mocked(listArtifacts).mockResolvedValue({
      items: [stack],
      total: 1,
    } as unknown as Awaited<ReturnType<typeof listArtifacts>>);
    vi.mocked(listArtifactPackages).mockResolvedValue({ items: [], total: 0 } as never);
    vi.mocked(listDeviceTypes).mockResolvedValue([]);
    vi.mocked(getStackUpdates).mockResolvedValue([
      {
        service: "web",
        current_image: "registry.example.com/acme/web:1.4",
        current_digest: null,
        image: "registry.example.com/acme/web:1.5",
        digest: `sha256:${"d".repeat(64)}`,
        pushed_at: "2027-01-01T19:58:07Z",
        tag_moved: false,
      },
    ] as never);
    vi.mocked(saveStack).mockResolvedValue({
      artifact: { ...stack, id: "art-4", version: "4" },
      compose: "",
      warnings: [],
    } as never);
    function Deployments() {
      const location = useLocation();
      return (
        <p>
          Deploy page {location.search} {location.state?.notice}
        </p>
      );
    }
    render(
      <QueryClientProvider client={new QueryClient()}>
        <MemoryRouter
          initialEntries={["/organizations/org-1/artifacts/docker_compose/camera-stack"]}
        >
          <Routes>
            <Route
              path="/organizations/:organizationId/artifacts/:kind/:name"
              element={<ArtifactVersionsPage />}
            />
            <Route path="/organizations/:organizationId/deployments" element={<Deployments />} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );
  }

  it("opens Deploy for the saved version", async () => {
    renderPage("owner");
    await userEvent.click(await screen.findByRole("button", { name: "Update stack to web:1.5" }));
    const page = await screen.findByText(/Deploy page/);
    expect(page).toHaveTextContent("artifact_id=art-4");
    expect(page).toHaveTextContent("Saved version 4 of camera-stack");
  });
});
