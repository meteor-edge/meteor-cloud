import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { listDeployments, listEndpoints, listEnrollmentKeys } from "@/api/fleet";
import { Loading, LoadingRow } from "@/components/ui/loading";
import { DeploymentsPage } from "@/pages/deployments/DeploymentsPage";
import { EndpointsPage } from "@/pages/endpoints/EndpointsPage";
import { ApiKeysPage } from "@/pages/fleet/ApiKeysPage";

vi.mock("@/auth/AuthContext", () => ({
  useAuth: () => ({ token: "test-token" }),
}));

vi.mock("@/api/organizations", () => ({
  getOrganization: vi.fn(async () => ({ id: "org-1", name: "Acme", current_user_role: "viewer" })),
}));

vi.mock("@/api/fleet", async () => {
  const actual = await vi.importActual<typeof import("@/api/fleet")>("@/api/fleet");
  return {
    ...actual,
    listArtifactPackages: vi.fn(async () => ({ items: [], total: 0, page: 1, page_size: 100 })),
    listDeployments: vi.fn(),
    listEndpoints: vi.fn(),
    listEnrollmentKeys: vi.fn(),
    listEnrollmentRequests: vi.fn(async () => []),
    listDeviceTypes: vi.fn(async () => []),
    listDeviceGroups: vi.fn(async () => []),
  };
});

/** An answer the test sends when it wants to. */
function held<T>() {
  let send!: (value: T) => void;
  const promise = new Promise<T>((resolve) => (send = resolve));
  return { promise, send };
}

function renderPage(page: React.ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={["/organizations/org-1"]}>
        <Routes>
          <Route path="/organizations/:organizationId" element={page} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("Loading", () => {
  it("announces its label and hides the drawing from screen readers", () => {
    render(<Loading label="Loading devices…" />);
    const status = screen.getByRole("status");
    expect(status).toHaveTextContent("Loading devices…");
    expect(status.querySelector("svg")).toHaveAttribute("aria-hidden", "true");
  });

  it("fills one table row", () => {
    render(
      <table>
        <tbody>
          <LoadingRow colSpan={6} label="Loading rules…" />
        </tbody>
      </table>,
    );
    const cell = screen.getByRole("cell");
    expect(cell).toHaveAttribute("colspan", "6");
    expect(within(cell).getByRole("status")).toHaveTextContent("Loading rules…");
  });
});

describe("lists that are still loading", () => {
  beforeEach(() => vi.clearAllMocks());

  it.each([
    {
      name: "deployments",
      page: <DeploymentsPage />,
      api: () => vi.mocked(listDeployments),
      answer: { items: [], total: 0, page: 1, page_size: 20 },
      loading: "Loading deployments…",
      empty: /No deployments yet/,
    },
    {
      name: "endpoints",
      page: <EndpointsPage />,
      api: () => vi.mocked(listEndpoints),
      answer: [],
      loading: "Loading endpoints…",
      empty: /No public URLs yet/,
    },
    {
      name: "API keys",
      page: <ApiKeysPage />,
      api: () => vi.mocked(listEnrollmentKeys),
      answer: [],
      loading: "Loading API keys…",
      empty: /No API keys yet/,
    },
  ])("$name: show the loader, and only then say the list is empty", async (item) => {
    const request = held<never>();
    item.api().mockReturnValue(request.promise);
    renderPage(item.page);

    expect(await screen.findByText(item.loading)).toBeInTheDocument();
    expect(screen.queryByText(item.empty)).not.toBeInTheDocument();

    request.send(item.answer as never);
    expect(await screen.findByText(item.empty)).toBeInTheDocument();
    expect(screen.queryByText(item.loading)).not.toBeInTheDocument();
  });
});
