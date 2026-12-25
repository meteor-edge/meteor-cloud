import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, expect, it, vi } from "vitest";

import { getSystemHealth, type ServiceHealth, type ServiceStatus } from "@/api/systemHealth";
import { SystemHealthCard } from "@/components/health/SystemHealthCard";
import { fetchHealth } from "@/lib/api";
import { HealthPage } from "@/pages/HealthPage";

const auth = vi.hoisted(() => ({ token: "test-token" as string | null }));
vi.mock("@/auth/AuthContext", () => ({ useAuth: () => auth }));
vi.mock("@/api/systemHealth", () => ({ getSystemHealth: vi.fn() }));
vi.mock("@/lib/api", () => ({ fetchHealth: vi.fn() }));

function service(name: string, status: ServiceStatus): ServiceHealth {
  return {
    key: name,
    name,
    technical_name: `${name} tech`,
    description: `${name} is for something.`,
    impact: `${name} impact.`,
    status,
  };
}

function show(page: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter>{page}</MemoryRouter>
    </QueryClientProvider>,
  );
}

function answer(...services: ServiceHealth[]) {
  vi.mocked(getSystemHealth).mockResolvedValue({ checked_at: "2026-12-25T10:00:00Z", services });
}

beforeEach(() => {
  auth.token = "test-token";
  vi.mocked(fetchHealth).mockResolvedValue({ status: "ok", service: "backend", version: "1" });
});

it("puts broken services first and says what does not work", async () => {
  answer(service("Main server", "working"), service("Exports", "off"), service("Charts", "down"));
  show(<HealthPage />);

  expect(await screen.findByText("1 service needs attention")).toBeInTheDocument();
  const rows = screen.getAllByRole("listitem");
  expect(within(rows[0]).getByText("Not running")).toBeInTheDocument();
  expect(rows[0]).toHaveTextContent("What does not work now: Charts impact.");
  expect(rows[1]).toHaveTextContent("While it is off: Exports impact.");
  expect(rows[2]).toHaveTextContent("Main server is for something.");
  expect(rows[2]).not.toHaveTextContent("impact");
});

it("says so when the main server does not answer", async () => {
  vi.mocked(fetchHealth).mockRejectedValue(new Error("Failed to fetch"));
  vi.mocked(getSystemHealth).mockRejectedValue(new Error("Failed to fetch"));
  show(<HealthPage />);
  expect(await screen.findByRole("alert")).toHaveTextContent("The main server does not answer");
});

it("asks signed-out visitors to sign in for the list", async () => {
  auth.token = null;
  show(<HealthPage />);
  expect(await screen.findByRole("link", { name: "Sign in" })).toBeInTheDocument();
});

it("summarizes on the overview", async () => {
  answer(service("Main server", "working"), service("Charts", "problem"));
  show(<SystemHealthCard token="test-token" />);
  expect(await screen.findByText(/1 of 2 services needs attention/)).toBeInTheDocument();
  expect(screen.getByText("Charts impact.")).toBeInTheDocument();
  expect(screen.queryByText("Main server")).not.toBeInTheDocument();
});
