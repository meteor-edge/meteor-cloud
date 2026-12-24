import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { createApplication, listApplications, updateApplication } from "@/api/fleet/applications";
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

function renderPage() {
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
}

describe("ApplicationsPage", () => {
  it("creates an application from just a name: any stream, receives commands", async () => {
    const user = userEvent.setup();
    renderPage();

    expect(await screen.findByText("No applications yet.")).toBeInTheDocument();
    expect(screen.queryByLabelText("Only send to")).not.toBeVisible();
    await user.type(screen.getByLabelText("Name"), "sample-python-env");
    await user.click(screen.getByRole("button", { name: "Create application" }));

    expect(createApplication).toHaveBeenCalledWith("t", "org-1", {
      slug: "sample-python-env",
      name: "sample-python-env",
      permissions: {
        publish_any: true,
        publish: [],
        read: [],
        subscribe: [],
        receive_commands: true,
      },
    });
  });

  it("limits streams only when asked to", async () => {
    const user = userEvent.setup();
    renderPage();

    await screen.findByText("No applications yet.");
    await user.type(screen.getByLabelText("Name"), "meter");
    await user.click(screen.getByText("Limit streams (advanced)"));
    await user.type(screen.getByLabelText("Only send to"), "energy.**");
    await user.click(screen.getByRole("button", { name: "Create application" }));

    expect(createApplication).toHaveBeenCalledWith("t", "org-1", {
      slug: "meter",
      name: "meter",
      permissions: {
        publish_any: false,
        publish: ["energy.**"],
        read: [],
        subscribe: [],
        receive_commands: true,
      },
    });
  });

  it("opens an old pattern-limited application to any stream", async () => {
    const user = userEvent.setup();
    vi.mocked(listApplications).mockResolvedValue([
      {
        id: "app-2",
        organization_id: "org-1",
        slug: "go-machine-monitor",
        name: "go-machine-monitor",
        description: "Created automatically when this app was deployed.",
        enabled: true,
        permissions: {
          publish: ["go-machine-monitor.**"],
          read: ["go-machine-monitor.**"],
          subscribe: ["go-machine-monitor.**"],
          receive_commands: false,
          send_commands: [],
        },
      },
    ]);
    vi.mocked(updateApplication).mockResolvedValue({} as never);
    renderPage();

    expect(await screen.findByText("Sends data to go-machine-monitor.** only")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Settings" }));
    const form = within(screen.getByRole("form", { name: "Settings of go-machine-monitor" }));
    await user.clear(form.getByLabelText("Only send to"));
    await user.click(form.getByLabelText("Receives commands"));
    await user.click(form.getByRole("button", { name: "Save" }));

    expect(updateApplication).toHaveBeenCalledWith("t", "org-1", "app-2", {
      permissions: {
        publish_any: true,
        publish: [],
        read: ["go-machine-monitor.**"],
        subscribe: ["go-machine-monitor.**"],
        receive_commands: true,
        send_commands: [],
      },
    });
  });

  it("keeps a no-send application unable to send when only commands change", async () => {
    const user = userEvent.setup();
    vi.mocked(listApplications).mockResolvedValue([
      {
        id: "app-3",
        organization_id: "org-1",
        slug: "listener",
        name: "listener",
        description: null,
        enabled: true,
        permissions: { publish: [], read: [], subscribe: [], receive_commands: false },
      },
    ]);
    vi.mocked(updateApplication).mockResolvedValue({} as never);
    renderPage();

    expect(await screen.findByText("Cannot send data")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Settings" }));
    const form = within(screen.getByRole("form", { name: "Settings of listener" }));
    expect(form.getByLabelText("Sends data")).not.toBeChecked();
    await user.click(form.getByLabelText("Receives commands"));
    await user.click(form.getByRole("button", { name: "Save" }));

    expect(updateApplication).toHaveBeenCalledWith("t", "org-1", "app-3", {
      permissions: {
        publish_any: false,
        publish: [],
        read: [],
        subscribe: [],
        receive_commands: true,
      },
    });
  });

  it("turns a name that starts with a digit into a valid slug", async () => {
    const user = userEvent.setup();
    renderPage();

    await screen.findByText("No applications yet.");
    await user.type(screen.getByLabelText("Name"), "3D Printer");
    await user.click(screen.getByRole("button", { name: "Create application" }));

    expect(createApplication).toHaveBeenCalledWith(
      "t",
      "org-1",
      expect.objectContaining({ slug: "app-3d-printer", name: "3D Printer" }),
    );
  });
});
