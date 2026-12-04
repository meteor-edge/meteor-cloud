import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { cancelDeployment, listDeployments } from "@/api/fleet";
import { DeploymentsPage } from "@/pages/deployments/DeploymentsPage";

vi.mock("@/auth/AuthContext", () => ({
  useAuth: () => ({ token: "test-token" }),
}));

vi.mock("@/api/organizations", () => ({
  getOrganization: vi.fn(async () => ({
    id: "org-1",
    name: "Acme",
    current_user_role: "operator",
  })),
}));

vi.mock("@/api/fleet", async () => {
  const actual = await vi.importActual<typeof import("@/api/fleet")>("@/api/fleet");
  return {
    ...actual,
    listDeployments: vi.fn(async () => ({
      items: [
        {
          id: "dep-1",
          organization_id: "org-1",
          artifact_id: "art-1",
          artifact: {
            id: "art-1",
            name: "camera-agent",
            version: "1.2.0",
            kind: "systemd",
            source: "file",
            image_ref: null,
          },
          name: "Plant A rollout",
          target: {},
          rollout: { strategy: "immediate" },
          status: "in_progress",
          provider: "native",
          provider_ref: "dep-1",
          counts: {
            pending: 2,
            updating: 0,
            succeeded: 1,
            failed: 0,
            cancelled: 0,
            queued: 0,
            skipped: 0,
            total: 3,
          },
          created_by_user_id: "user-1",
          rollback_of_deployment_id: null,
          created_at: "2026-10-16T12:00:00Z",
          updated_at: "2026-10-16T12:00:00Z",
        },
      ],
      total: 1,
      page: 1,
      page_size: 20,
    })),
    getArtifact: vi.fn(async () => ({ id: "art-1", name: "camera-agent", version: "1.2.0" })),
    cancelDeployment: vi.fn(async () => ({})),
  };
});

function renderPage(path = "/organizations/org-1/deployments") {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path="/organizations/:organizationId/deployments" element={<DeploymentsPage />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("DeploymentsPage", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("lists deployments and shows Deploy for operators", async () => {
    renderPage();
    expect(await screen.findByText("Plant A rollout")).toBeInTheDocument();
    expect(screen.getByText(/1\/3 succeeded/i)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /^deploy$/i })).toBeInTheDocument();
  });

  it("reloads deployment progress", async () => {
    const user = userEvent.setup();
    renderPage();
    expect(await screen.findByText("Plant A rollout")).toBeInTheDocument();
    const before = vi.mocked(listDeployments).mock.calls.length;
    await user.click(screen.getByRole("button", { name: "Refresh deployments" }));
    await waitFor(() =>
      expect(vi.mocked(listDeployments).mock.calls.length).toBeGreaterThan(before),
    );
  });

  it("links each Deploy to its artifact version", async () => {
    renderPage();
    expect(await screen.findByRole("link", { name: "camera-agent 1.2.0" })).toHaveAttribute(
      "href",
      "/organizations/org-1/artifacts/systemd/camera-agent?version=1.2.0",
    );
  });

  it("filters to one artifact version's Deploys", async () => {
    renderPage("/organizations/org-1/deployments?artifact_id=art-1");
    expect(await screen.findByText(/deploys of/i)).toBeInTheDocument();
    expect(vi.mocked(listDeployments).mock.calls[0][2]).toMatchObject({ artifact_id: "art-1" });
    expect(
      await screen.findByText("camera-agent 1.2.0", { selector: "strong" }),
    ).toBeInTheDocument();
  });

  it("cancels a running Deploy from its row", async () => {
    vi.spyOn(window, "confirm").mockReturnValue(true);
    const user = userEvent.setup();
    renderPage();
    await user.click(await screen.findByRole("button", { name: "Cancel Plant A rollout" }));
    expect(cancelDeployment).toHaveBeenCalledWith("test-token", "org-1", "dep-1");
    // An immediate Deploy in progress offers no pause, and nothing to roll back yet.
    expect(screen.queryByRole("button", { name: /^Pause/ })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^Rollback/ })).not.toBeInTheDocument();
  });
});
