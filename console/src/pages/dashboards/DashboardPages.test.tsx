import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import * as api from "@/api/dashboards";
import { ApiError } from "@/api/http";
import { addDays, toDay } from "@/lib/dashboardRange";

import { DashboardPage } from "./DashboardPage";
import { DashboardsPage } from "./DashboardsPage";

const role = vi.hoisted(() => ({ current: "developer" }));

vi.mock("@/auth/AuthContext", () => ({ useAuth: () => ({ token: "test-token" }) }));
vi.mock("@/context/OrganizationContext", () => ({
  useOrganizationContext: () => ({
    organizations: [{ id: "org-1", current_user_role: role.current }],
  }),
}));
vi.mock("@/api/dashboards", () => ({
  listDashboards: vi.fn(),
  getDashboard: vi.fn(),
  getMetricRetention: vi.fn(async () => ({
    device_days: 730,
    device_minute_days: 30,
    app_days: 90,
  })),
  getPanelData: vi.fn(),
}));
vi.mock("@/api/fleet/deviceGroups", () => ({
  listDeviceGroups: vi.fn(async () => [{ id: "g-1", name: "Line 1" }]),
}));
vi.mock("@/api/fleet", () => ({
  listDevices: vi.fn(async () => ({
    items: [
      { id: "dev-1", name: "pump-1", status: "online", is_enabled: true },
      { id: "dev-2", name: "pump-2", status: "online", is_enabled: true },
    ],
    total: 2,
    page: 1,
    page_size: 50,
  })),
  getDevice: vi.fn(async (_t: string, _o: string, id: string) => ({
    id,
    name: id === "dev-1" ? "pump-1" : "pump-2",
  })),
}));

const panel = (over: Partial<api.Panel> = {}): api.Panel => ({
  id: "p1",
  title: "",
  type: "line",
  metrics: [{ source: "app", application_id: "app-1", stream: "heating.metrics", name: "temp" }],
  devices: { mode: "dashboard", device_ids: [], device_group_id: null },
  combine: false,
  aggregate: null,
  sort: "highest",
  unit: null,
  width: 1,
  ...over,
});

const dashboard = (over: Partial<api.Dashboard> = {}): api.Dashboard => ({
  id: "dash-1",
  organization_id: "org-1",
  name: "Heating",
  panels: [panel()],
  default_device_id: "dev-1",
  default_device_group_id: null,
  default_all_devices: false,
  version: 1,
  created_at: "2026-12-25T10:00:00Z",
  updated_at: "2026-12-25T10:00:00Z",
  ...over,
});

const panelData = (over: Partial<api.PanelData> = {}): api.PanelData => ({
  range: "24h",
  start: "2026-12-24T12:00:00Z",
  end: "2026-12-25T12:00:00Z",
  bucket_seconds: 300,
  metrics: [
    {
      label: "Temp",
      unit: "°C",
      application_name: "Heating app",
      devices: 1,
      aggregate: null,
      highest: null,
      lowest: null,
    },
  ],
  devices_total: 1,
  devices_reporting: 1,
  devices_shown: 1,
  series: [
    {
      metric: 0,
      device_id: "dev-1",
      device_name: "pump-1",
      points: [{ t: "2026-12-25T10:00:00Z", avg: 21.5, min: 20, max: 23, count: 1 }],
    },
  ],
  value: null,
  rows: [],
  ...over,
});

function Address() {
  return <output aria-label="address">{useLocation().search}</output>;
}

function open(path: string) {
  return render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      <MemoryRouter initialEntries={[path]}>
        <Address />
        <Routes>
          <Route path="/organizations/:organizationId/dashboards" element={<DashboardsPage />} />
          <Route
            path="/organizations/:organizationId/dashboards/:dashboardId"
            element={<DashboardPage />}
          />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  vi.clearAllMocks();
  role.current = "developer";
  vi.mocked(api.getDashboard).mockResolvedValue(dashboard());
  vi.mocked(api.getPanelData).mockResolvedValue(panelData());
});

describe("DashboardsPage", () => {
  it("lists dashboards with who changed them", async () => {
    vi.mocked(api.listDashboards).mockResolvedValue([
      {
        id: "dash-1",
        name: "Heating",
        panel_count: 1,
        updated_at: new Date().toISOString(),
        updated_by_name: "Sam",
      },
    ]);
    open("/organizations/org-1/dashboards");
    const link = await screen.findByRole("link", { name: /Heating/ });
    expect(link).toHaveAttribute("href", "/organizations/org-1/dashboards/dash-1");
    expect(link).toHaveTextContent("1 panel · changed just now by Sam");
  });

  it("explains itself when there are none", async () => {
    vi.mocked(api.listDashboards).mockResolvedValue([]);
    open("/organizations/org-1/dashboards");
    expect(await screen.findByText("No dashboards yet")).toBeInTheDocument();
  });
});

describe("DashboardPage", () => {
  const path = "/organizations/org-1/dashboards/dash-1";

  it("shows panels for the default device, named after their metrics", async () => {
    open(path);
    const region = await screen.findByRole("region", { name: "Temp" });
    expect(within(region).getByText("Heating app")).toBeInTheDocument();
    expect(
      await within(region).findByRole("group", { name: /Temp over the last 24h/ }),
    ).toBeInTheDocument();
    expect(api.getPanelData).toHaveBeenCalledWith("test-token", "org-1", {
      panel: panel(),
      device_id: "dev-1",
      range: "24h",
    });
    expect(within(region).getByRole("link", { name: "Create alert for Temp" })).toHaveAttribute(
      "href",
      "/organizations/org-1/rules/new?app=app-1&stream=heating.metrics&c=temp%3Agt%3A23&device=dev-1",
    );
  });

  it("keeps the device and the range in the address", async () => {
    open(`${path}?device=dev-2&range=7d`);
    await waitFor(() =>
      expect(api.getPanelData).toHaveBeenCalledWith(
        "test-token",
        "org-1",
        expect.objectContaining({ device_id: "dev-2", range: "7d" }),
      ),
    );
    fireEvent.click(screen.getByRole("radio", { name: "1h" }));
    expect(screen.getByLabelText("address")).toHaveTextContent("?device=dev-2&range=1h");
  });

  it("shows days of one's own, no further back than data is kept", async () => {
    open(`${path}?range=7d`);
    fireEvent.click(await screen.findByRole("button", { name: "Custom" }));
    const form = screen.getByRole("dialog", { name: "Custom range" });
    const first = within(form).getByLabelText("First day");
    const last = within(form).getByLabelText("Last day");
    const today = toDay(new Date());
    // The panel shows app data, kept 90 days.
    await waitFor(() => expect(first).toHaveAttribute("min", addDays(today, -89)));
    expect(last).toHaveAttribute("max", today);
    expect(within(form).getByText("Data is kept for 90 days.")).toBeInTheDocument();

    fireEvent.change(first, { target: { value: addDays(today, -120) } });
    expect(within(form).getByRole("alert")).toHaveTextContent(/Data is kept for 90 days/);
    expect(within(form).getByRole("button", { name: "Show" })).toBeDisabled();

    const [from, to] = [addDays(today, -20), addDays(today, -10)];
    fireEvent.change(first, { target: { value: from } });
    fireEvent.change(last, { target: { value: to } });
    fireEvent.click(within(form).getByRole("button", { name: "Show" }));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(screen.getByLabelText("address")).toHaveTextContent(`?from=${from}&to=${to}`);
    await waitFor(() =>
      expect(api.getPanelData).toHaveBeenLastCalledWith("test-token", "org-1", {
        panel: panel(),
        device_id: "dev-1",
        // Whole days where the person is, the last one included.
        start: new Date(`${from}T00:00:00`).toISOString(),
        end: new Date(`${addDays(to, 1)}T00:00:00`).toISOString(),
      }),
    );
    // Back to one of the usual ranges.
    fireEvent.click(screen.getByRole("radio", { name: "24h" }));
    expect(screen.getByLabelText("address")).toHaveTextContent("?range=24h");
    expect(screen.getByRole("button", { name: "Custom" })).toBeInTheDocument();
  });

  it("offers no range longer than data is kept", async () => {
    vi.mocked(api.getMetricRetention).mockResolvedValueOnce({
      device_days: 14,
      device_minute_days: 14,
      app_days: 14,
    });
    open(path);
    await waitFor(() => expect(screen.queryByRole("radio", { name: "30d" })).toBeNull());
    expect(screen.getByRole("radio", { name: "7d" })).toBeInTheDocument();
  });

  it("asks for a device when none is chosen, and does not load the panel", async () => {
    open(`${path}?device=`);
    expect(await screen.findByText(/Choose a device or a group at the top/)).toBeInTheDocument();
    expect(api.getPanelData).not.toHaveBeenCalled();
  });

  it("hides the device picker when no panel follows it", async () => {
    vi.mocked(api.getDashboard).mockResolvedValue(
      dashboard({
        panels: [panel({ devices: { mode: "all", device_ids: [], device_group_id: null } })],
      }),
    );
    open(path);
    await screen.findByRole("region", { name: "Temp" });
    expect(screen.queryByRole("radiogroup", { name: /dashboard shows/ })).not.toBeInTheDocument();
    expect(api.getPanelData).toHaveBeenCalledWith(
      "test-token",
      "org-1",
      expect.not.objectContaining({ device_id: expect.anything() }),
    );
  });

  it("shows a table of devices and says how many are left out", async () => {
    vi.mocked(api.getDashboard).mockResolvedValue(
      dashboard({ panels: [panel({ type: "table", title: "Hottest" })] }),
    );
    vi.mocked(api.getPanelData).mockResolvedValue(
      panelData({
        series: [],
        devices_total: 130,
        devices_reporting: 120,
        devices_shown: 100,
        rows: [
          {
            device_id: "dev-1",
            device_name: "pump-1",
            values: [{ value: 88.25, at: "2026-12-25T10:00:00Z" }],
          },
        ],
      }),
    );
    open(path);
    const region = await screen.findByRole("region", { name: "Hottest" });
    expect(await within(region).findByRole("link", { name: "pump-1" })).toBeInTheDocument();
    expect(within(region).getByText("88.25 °C")).toBeInTheDocument();
    expect(
      within(region).getByText(
        "Showing 100 of 120 devices · 10 devices without data in this range",
      ),
    ).toBeInTheDocument();
  });

  it("says when a panel leaves devices out", async () => {
    vi.mocked(api.getPanelData).mockResolvedValue(
      panelData({ devices_total: 5010, devices_reporting: 5000, devices_shown: 5000 }),
    );
    open(path);
    expect(
      await screen.findByText("10 more left out: a panel covers 5000 at most"),
    ).toBeInTheDocument();
  });

  it("loads a dashboard that failed again on refresh", async () => {
    vi.mocked(api.getDashboard).mockRejectedValueOnce(new Error("offline"));
    open(path);
    expect(await screen.findByRole("alert")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Refresh dashboard" }));
    expect(await screen.findByRole("region", { name: "Temp" })).toBeInTheDocument();
  });

  it("says when the open dashboard can no longer be loaded", async () => {
    open(path);
    await screen.findByRole("region", { name: "Temp" });
    vi.mocked(api.getDashboard).mockRejectedValue(new ApiError(404, "not_found", "It is gone."));
    fireEvent.click(screen.getByRole("button", { name: "Refresh dashboard" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("It is gone.");
  });

  it("offers no download of a panel that is refused now", async () => {
    open(path);
    expect(await screen.findByRole("button", { name: "Download Temp as CSV" })).toBeInTheDocument();
    vi.mocked(api.getPanelData).mockRejectedValue(new ApiError(403, "forbidden", "No access."));
    fireEvent.click(screen.getByRole("button", { name: "Refresh dashboard" }));
    expect(await screen.findByText("No access.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Download Temp as CSV" })).not.toBeInTheDocument();
  });

  it("shows the newest value as a big number", async () => {
    vi.mocked(api.getDashboard).mockResolvedValue(
      dashboard({ panels: [panel({ type: "number" })] }),
    );
    vi.mocked(api.getPanelData).mockResolvedValue(
      panelData({
        value: { value: 21.5, at: new Date().toISOString() },
        metrics: [
          {
            label: "Temp",
            unit: "°C",
            application_name: "",
            devices: 3,
            aggregate: "average",
            highest: null,
            lowest: null,
          },
        ],
        devices_total: 3,
        devices_reporting: 3,
        devices_shown: 3,
      }),
    );
    open(path);
    expect(await screen.findByText("21.5 °C", { selector: "span.text-4xl" })).toBeInTheDocument();
    expect(screen.getByText("Average of 3 devices")).toBeInTheDocument();
  });

  it("counts the devices of each metric by itself", async () => {
    const [metric] = panelData({}).metrics;
    vi.mocked(api.getPanelData).mockResolvedValue(
      panelData({
        metrics: [
          { ...metric, label: "Power", aggregate: "total", devices: 1 },
          { ...metric, label: "Energy", aggregate: "total", devices: 2 },
        ],
        devices_total: 2,
        devices_reporting: 2,
        devices_shown: 2,
      }),
    );
    open(path);
    expect(
      await screen.findByText(/Power: Total of 1 device · Energy: Total of 2 devices/),
    ).toBeInTheDocument();
  });

  it("shows a group as one, and leads to the devices that stand out", async () => {
    vi.mocked(api.getPanelData).mockResolvedValue(
      panelData({
        metrics: [
          {
            label: "Power",
            unit: "kW",
            application_name: "",
            devices: 12,
            aggregate: "total",
            highest: { device_id: "dev-2", device_name: "pump-2", value: 7 },
            lowest: { device_id: "dev-1", device_name: "pump-1", value: 1.5 },
          },
        ],
        devices_total: 12,
        devices_reporting: 12,
        devices_shown: 12,
      }),
    );
    open(`${path}?device=dev-1`);
    fireEvent.click(await screen.findByRole("radio", { name: "Device group" }));
    expect(await screen.findByText(/Choose a device or a group at the top/)).toBeInTheDocument();
    await screen.findByRole("option", { name: "Line 1" });
    fireEvent.change(screen.getByRole("combobox", { name: /group/ }), { target: { value: "g-1" } });
    expect(screen.getByLabelText("address")).toHaveTextContent("?group=g-1");
    await waitFor(() =>
      expect(api.getPanelData).toHaveBeenLastCalledWith("test-token", "org-1", {
        panel: panel(),
        device_group_id: "g-1",
        range: "24h",
      }),
    );
    expect(await screen.findByText("Total of 12 devices")).toBeInTheDocument();
    // The alert watches the same total, so it starts above that.
    expect(screen.getByRole("link", { name: /Create alert/ })).toHaveAttribute(
      "href",
      expect.stringMatching(/group=g-1&combine=total&.*%3Agt%3A23$/),
    );

    fireEvent.change(screen.getByRole("combobox", { name: "Show" }), {
      target: { value: "lowest" },
    });
    await waitFor(() =>
      expect(api.getPanelData).toHaveBeenLastCalledWith(
        "test-token",
        "org-1",
        expect.objectContaining({ device_group_id: "g-1", show: "lowest" }),
      ),
    );
    // The same dashboard for the device at the top of the group.
    fireEvent.click(await screen.findByRole("link", { name: "pump-2" }));
    expect(screen.getByLabelText("address")).toHaveTextContent("device=dev-2");
    expect(screen.getByLabelText("address")).not.toHaveTextContent("group=");
    expect(screen.getByRole("radio", { name: "One device" })).toBeChecked();
    expect(screen.queryByRole("combobox", { name: "Show" })).not.toBeInTheDocument();
  });

  it("opens on what the dashboard was saved with", async () => {
    vi.mocked(api.getDashboard).mockResolvedValue(
      dashboard({ default_device_id: null, default_all_devices: true }),
    );
    open(`${path}?show=each`);
    await waitFor(() =>
      expect(api.getPanelData).toHaveBeenCalledWith(
        "test-token",
        "org-1",
        expect.objectContaining({ all_devices: true, show: "each" }),
      ),
    );
    expect(screen.getByRole("radio", { name: "All devices" })).toBeChecked();
  });

  it("one broken panel does not take the others down", async () => {
    vi.mocked(api.getPanelData).mockImplementation(async (_t, _o, body) => {
      if (body.panel.title === "Broken") {
        throw new ApiError(404, "device_group_not_found", "This device group no longer exists.");
      }
      return panelData();
    });
    // Panels that ask for the same data share it whatever their title, so change the type.
    vi.mocked(api.getDashboard).mockResolvedValue(
      dashboard({ panels: [panel(), panel({ id: "p2", title: "Broken", type: "table" })] }),
    );
    open(path);
    expect(await screen.findByText("This device group no longer exists.")).toBeInTheDocument();
    expect(await screen.findByRole("region", { name: "Temp" })).toBeInTheDocument();
  });

  it("offers no alert to someone who cannot edit rules", async () => {
    role.current = "viewer";
    open(path);
    await screen.findByRole("group", { name: /Temp over/ });
    expect(screen.queryByRole("link", { name: /Create alert/ })).not.toBeInTheDocument();
  });
});
