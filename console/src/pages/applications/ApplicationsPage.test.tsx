import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { createApplication, listApplications } from "@/api/fleet/applications";
import { ApplicationsPage } from "@/pages/applications/ApplicationsPage";

vi.mock("@/api/fleet/applications", () => ({
  listApplications: vi.fn(),
  createApplication: vi.fn(),
  updateApplication: vi.fn(),
}));
vi.mock("@/auth/AuthContext", () => ({
  useAuth: () => ({ token: "t" }),
}));
vi.mock("@/pages/rules/shared", async () => {
  const actual =
    await vi.importActual<typeof import("@/pages/rules/shared")>("@/pages/rules/shared");
  return { ...actual, useOrgRole: () => "owner" };
});

beforeEach(() => {
  vi.mocked(listApplications).mockResolvedValue([]);
  vi.mocked(createApplication).mockResolvedValue({
    id: "app-1",
    organization_id: "org-1",
    slug: "sample-python-env",
    name: "sample-python-env",
    description: null,
    enabled: true,
    permissions: { publish: ["sample.env.**"] },
  });
});

describe("ApplicationsPage", () => {
  it("creates an application from the form", async () => {
    const user = userEvent.setup();
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={["/organizations/org-1/applications"]}>
          <Routes>
            <Route
              path="/organizations/:organizationId/applications"
              element={<ApplicationsPage />}
            />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    expect(await screen.findByText("No applications yet.")).toBeInTheDocument();
    await user.type(screen.getByLabelText("Name"), "sample-python-env");
    await user.type(screen.getByLabelText("Publish streams"), "sample.env.**");
    await user.click(screen.getByRole("button", { name: "Create application" }));

    expect(createApplication).toHaveBeenCalledWith("t", "org-1", {
      slug: "sample-python-env",
      name: "sample-python-env",
      permissions: {
        publish: ["sample.env.**"],
        read: ["sample.env.**"],
        subscribe: ["sample.env.**"],
        receive_commands: false,
      },
    });
  });
});
