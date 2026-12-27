import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, expect, it, vi } from "vitest";

import {
  addAlertChannel,
  getSystemHealth,
  getSystemUptime,
  listAlertChannels,
  testAlertChannel,
  type ServiceHealth,
  type ServiceStatus,
} from "@/api/systemHealth";
import { SystemHealthCard } from "@/components/health/SystemHealthCard";
import { fetchHealth } from "@/lib/api";
import { HealthPage } from "@/pages/HealthPage";

const tokenFor = (platform_admin: boolean) => `x.${btoa(JSON.stringify({ platform_admin }))}.x`;
const admin = tokenFor(true);
const auth = vi.hoisted(() => ({ token: null as string | null }));
vi.mock("@/auth/AuthContext", () => ({ useAuth: () => auth }));
vi.mock("@/api/systemHealth", () => ({
  addAlertChannel: vi.fn(),
  deleteAlertChannel: vi.fn(),
  getSystemHealth: vi.fn(),
  getSystemUptime: vi.fn(),
  listAlertChannels: vi.fn(),
  testAlertChannel: vi.fn(),
}));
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
  vi.clearAllMocks();
  auth.token = admin;
  vi.mocked(getSystemUptime).mockRejectedValue(new Error("no database"));
  vi.mocked(listAlertChannels).mockResolvedValue({ email_available: true, channels: [] });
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

it.each([null, "broken", tokenFor(false)])("is closed to everyone else (%s)", (token) => {
  auth.token = token;
  show(
    <>
      <HealthPage />
      <SystemHealthCard token={token} />
    </>,
  );
  expect(screen.getByText(/Only platform admins/)).toBeInTheDocument();
  expect(screen.queryByRole("region", { name: "System health" })).not.toBeInTheDocument();
  expect(getSystemHealth).not.toHaveBeenCalled();
});

it("summarizes on the overview", async () => {
  answer(service("Main server", "working"), service("Charts", "problem"));
  show(<SystemHealthCard token={admin} />);
  expect(await screen.findByText(/1 of 2 services needs attention/)).toBeInTheDocument();
  expect(screen.getByText("Charts impact.")).toBeInTheDocument();
  expect(screen.queryByText("Main server")).not.toBeInTheDocument();
});

function uptimeAnswer() {
  vi.mocked(getSystemUptime).mockResolvedValue({
    monitoring: true,
    services: [
      {
        key: "Charts",
        percent: 98.5,
        days: [
          { day: "2026-12-24", percent: null },
          { day: "2026-12-25", percent: 98.5 },
        ],
      },
    ],
    incidents: [
      {
        id: "1",
        service_key: "Charts",
        name: "Charts",
        started_at: "2026-12-25T08:00:00Z",
        ended_at: "2026-12-25T08:20:00Z",
      },
      {
        id: "2",
        service_key: "Exports",
        name: "Exports",
        started_at: "2026-12-25T09:00:00Z",
        ended_at: null,
      },
    ],
  });
}

it("shows uptime per day and past problems", async () => {
  answer(service("Charts", "working"));
  uptimeAnswer();
  show(<HealthPage />);

  expect(await screen.findByText("98.5% uptime")).toBeInTheDocument();
  expect(screen.getByTitle(/: not checked/)).toBeInTheDocument();
  expect(screen.getByTitle(/worked 98.5% of the time/)).toBeInTheDocument();
  expect(screen.getByText(/, for 20\s?m/)).toBeInTheDocument();
  expect(screen.getByText(/not solved yet/)).toBeInTheDocument();
});

it("keeps the service list when the uptime cannot be loaded", async () => {
  answer(service("Main database", "down"));
  show(<HealthPage />);
  expect(await screen.findByText("1 service needs attention")).toBeInTheDocument();
  expect(screen.queryByRole("region", { name: "Alerts" })).not.toBeInTheDocument();
});

it("adds an email alert and sends a test", async () => {
  const user = userEvent.setup();
  answer(service("Charts", "working"));
  uptimeAnswer();
  const channel = {
    id: "c1",
    kind: "email" as const,
    label: "me@example.com",
    created_at: "2026-12-25T08:00:00Z",
  };
  vi.mocked(addAlertChannel).mockResolvedValue(channel);
  vi.mocked(testAlertChannel).mockResolvedValue({ delivered: false, error: "HTTP 500." });
  show(<HealthPage />);

  await user.click(await screen.findByRole("button", { name: "Add alert" }));
  await user.type(screen.getByLabelText("Email addresses"), "me@example.com, you@example.com");
  vi.mocked(listAlertChannels).mockResolvedValue({ email_available: true, channels: [channel] });
  await user.click(screen.getByRole("button", { name: "Save alert" }));
  expect(addAlertChannel).toHaveBeenCalledWith(admin, {
    kind: "email",
    recipients: ["me@example.com", "you@example.com"],
  });

  await user.click(await screen.findByRole("button", { name: "Send test" }));
  expect(await screen.findByText("Not delivered. HTTP 500.")).toBeInTheDocument();
});

it("says what is missing for email", async () => {
  const user = userEvent.setup();
  answer(service("Charts", "working"));
  uptimeAnswer();
  vi.mocked(listAlertChannels).mockResolvedValue({ email_available: false, channels: [] });
  show(<HealthPage />);
  await user.click(await screen.findByRole("button", { name: "Add alert" }));
  await user.selectOptions(screen.getByLabelText("Send to"), "email");
  expect(screen.getByText(/Email needs a mail server/)).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Save alert" })).toBeDisabled();
});
