import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { Link, MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import * as api from "@/api/dashboards";
import { ApiError } from "@/api/http";
import { newPanel } from "@/lib/dashboards";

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
  listDashboards: vi.fn(async () => []),
  getDashboard: vi.fn(),
  getPanelData: vi.fn(),
  getMetricRetention: vi.fn(async () => ({
    device_days: 730,
    device_minute_days: 30,
    app_days: 90,
  })),
  createDashboard: vi.fn(),
  updateDashboard: vi.fn(),
  deleteDashboard: vi.fn(async () => undefined),
  listMetrics: vi.fn(),
}));
vi.mock("@/api/fleet/deviceGroups", () => ({
  listDeviceGroups: vi.fn(async () => [{ id: "grp-1", name: "Hall A" }]),
}));
vi.mock("@/api/fleet", () => ({
  listDevices: vi.fn(async () => ({
    items: [{ id: "dev-1", name: "pump-1", status: "online", is_enabled: true }],
    total: 1,
    page: 1,
    page_size: 50,
  })),
  getDevice: vi.fn(async (_t: string, _o: string, id: string) => ({ id, name: "pump-1" })),
}));

const cpu = { source: "device" as const, application_id: null, stream: "", name: "cpu_percent" };
const temp = {
  source: "app" as const,
  application_id: "app-1",
  stream: "heating.metrics",
  name: "temp_c",
};
const info = (ref: api.MetricRef, label: string, unit: string, app = ""): api.MetricInfo => ({
  ...ref,
  label,
  unit,
  application_name: app,
  devices: 3,
  last_seen: "2026-12-25T10:00:00Z",
});

const stored: api.Dashboard = {
  id: "dash-1",
  organization_id: "org-1",
  name: "Heating",
  panels: [
    newPanel({ id: "a", title: "First", metrics: [cpu] }),
    newPanel({ id: "b", title: "Second", metrics: [cpu], type: "table" }),
  ],
  default_device_id: "dev-1",
  default_device_group_id: null,
  default_all_devices: false,
  version: 4,
  created_at: "2026-12-25T10:00:00Z",
  updated_at: "2026-12-25T10:00:00Z",
};

function open(path: string) {
  return render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      <MemoryRouter initialEntries={[`/organizations/org-1/dashboards${path}`]}>
        <Link to="/elsewhere">Menu link</Link>
        <Link to="/organizations/org-1/dashboards/dash-2">Other dashboard</Link>
        <Routes>
          <Route path="/elsewhere" element={<p>Elsewhere</p>} />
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

const click = (name: string | RegExp, within_: ReturnType<typeof within> = screen) =>
  fireEvent.click(within_.getByRole("button", { name }));

beforeEach(() => {
  vi.clearAllMocks();
  role.current = "developer";
  vi.spyOn(window, "confirm").mockReturnValue(true);
  vi.mocked(api.getDashboard).mockResolvedValue(stored);
  vi.mocked(api.updateDashboard).mockImplementation(async (_t, _o, _id, body) => ({
    ...stored,
    ...body,
    version: body.version + 1,
  }));
  vi.mocked(api.createDashboard).mockImplementation(async (_t, _o, body) => ({
    ...stored,
    ...body,
  }));
  vi.mocked(api.listMetrics).mockResolvedValue({
    metrics: [info(cpu, "CPU usage", "%"), info(temp, "Temp", "°C", "Heating app")],
    more: 0,
  });
  vi.mocked(api.getPanelData).mockResolvedValue({
    range: "24h",
    start: "2026-12-24T12:00:00Z",
    end: "2026-12-25T12:00:00Z",
    bucket_seconds: 300,
    metrics: [
      {
        label: "Metric",
        unit: "",
        application_name: "",
        devices: 0,
        aggregate: null,
        highest: null,
        lowest: null,
      },
    ],
    devices_total: 1,
    devices_reporting: 0,
    devices_shown: 0,
    series: [],
    value: null,
    rows: [],
  });
});
afterEach(() => vi.restoreAllMocks());

describe("editing a dashboard", () => {
  it("renames, reorders and removes panels, then saves from the version it started with", async () => {
    open("/dash-1");
    fireEvent.click(await screen.findByRole("button", { name: "Edit" }));
    fireEvent.change(screen.getByLabelText("Dashboard name"), { target: { value: " Boilers " } });
    click("Move Second earlier");
    expect(screen.getByRole("button", { name: "Move Second earlier" })).toBeDisabled();
    click("Remove First");
    expect(api.updateDashboard).not.toHaveBeenCalled();
    click("Save");
    await screen.findByRole("heading", { name: "Boilers" });
    expect(api.updateDashboard).toHaveBeenCalledWith("test-token", "org-1", "dash-1", {
      name: "Boilers",
      panels: [stored.panels[1]],
      default_device_id: "dev-1",
      default_device_group_id: null,
      default_all_devices: false,
      version: 4,
    });
  });

  it("can be made to open on a group", async () => {
    open("/dash-1");
    fireEvent.click(await screen.findByRole("button", { name: "Edit" }));
    fireEvent.click(screen.getByRole("radio", { name: "Device group" }));
    await screen.findByRole("option", { name: "Hall A" });
    fireEvent.change(screen.getByRole("combobox", { name: /opens on: group/ }), {
      target: { value: "grp-1" },
    });
    click("Save");
    await waitFor(() =>
      expect(api.updateDashboard).toHaveBeenCalledWith(
        "test-token",
        "org-1",
        "dash-1",
        expect.objectContaining({
          default_device_id: null,
          default_device_group_id: "grp-1",
          default_all_devices: false,
        }),
      ),
    );
  });

  it("asks before dropping changes", async () => {
    vi.mocked(window.confirm).mockReturnValue(false);
    open("/dash-1");
    fireEvent.click(await screen.findByRole("button", { name: "Edit" }));
    click("Cancel"); // nothing changed: no question
    expect(window.confirm).not.toHaveBeenCalled();
    click("Edit");
    click("Remove First");
    click("Cancel");
    expect(window.confirm).toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "Save" })).toBeInTheDocument();
  });

  it("asks before a link anywhere drops changes", async () => {
    vi.mocked(window.confirm).mockReturnValue(false);
    open("/dash-1");
    fireEvent.click(await screen.findByRole("button", { name: "Edit" }));
    click("Remove First");
    fireEvent.click(screen.getByRole("link", { name: "Menu link" }));
    expect(window.confirm).toHaveBeenCalledWith("Leave without saving your changes?");
    expect(screen.getByRole("button", { name: "Save" })).toBeInTheDocument();
    vi.mocked(window.confirm).mockReturnValue(true);
    fireEvent.click(screen.getByRole("link", { name: "Menu link" }));
    expect(await screen.findByText("Elsewhere")).toBeInTheDocument();
  });

  it("does not carry edits over to another dashboard", async () => {
    open("/dash-1");
    fireEvent.click(await screen.findByRole("button", { name: "Edit" }));
    click("Remove First");
    vi.mocked(api.getDashboard).mockResolvedValue({ ...stored, id: "dash-2", name: "Cooling" });
    fireEvent.click(screen.getByRole("link", { name: "Other dashboard" }));
    expect(await screen.findByRole("heading", { name: "Cooling" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Save" })).not.toBeInTheDocument();
  });

  it("keeps what is changed while a save runs", async () => {
    let finish = () => {};
    vi.mocked(api.updateDashboard).mockImplementationOnce(
      (_t, _o, _id, body) =>
        new Promise((resolve) => {
          finish = () => resolve({ ...stored, ...body, version: 5 });
        }),
    );
    open("/dash-1");
    fireEvent.click(await screen.findByRole("button", { name: "Edit" }));
    click("Remove First");
    click("Save");
    await waitFor(() => expect(api.updateDashboard).toHaveBeenCalled());
    fireEvent.change(screen.getByLabelText("Dashboard name"), { target: { value: "Boilers" } });
    finish();
    await waitFor(() => expect(screen.getByRole("button", { name: "Save" })).toBeEnabled());
    click("Save");
    await screen.findByRole("heading", { name: "Boilers" });
    expect(vi.mocked(api.updateDashboard).mock.calls[1][3]).toMatchObject({
      name: "Boilers",
      version: 5,
    });
  });

  it("keeps the changes when the newest version cannot be loaded", async () => {
    vi.mocked(api.updateDashboard).mockRejectedValue(
      new ApiError(409, "dashboard_changed", "Changed."),
    );
    open("/dash-1");
    fireEvent.click(await screen.findByRole("button", { name: "Edit" }));
    click("Remove First");
    click("Save");
    const load = await screen.findByRole("button", { name: "Load the newest version" });
    vi.mocked(api.getDashboard).mockRejectedValue(new ApiError(503, "down", "Try later."));
    fireEvent.click(load);
    expect(await screen.findByText("Try later.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Load the newest version" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Remove First" })).not.toBeInTheDocument();
  });

  it("can show a panel without a unit", async () => {
    open("/dash-1");
    fireEvent.click(await screen.findByRole("button", { name: "Edit" }));
    click("Edit First");
    const dialog = within(screen.getByRole("dialog"));
    fireEvent.click(dialog.getByLabelText("No unit"));
    click("Done", dialog);
    click("Save");
    await waitFor(() =>
      expect(vi.mocked(api.updateDashboard).mock.calls[0][3].panels[0].unit).toBe(""),
    );
  });

  it("never overwrites what someone else saved meanwhile", async () => {
    vi.mocked(api.updateDashboard).mockRejectedValueOnce(
      new ApiError(409, "dashboard_changed", "changed"),
    );
    open("/dash-1");
    fireEvent.click(await screen.findByRole("button", { name: "Edit" }));
    click("Remove First");
    click("Save");
    expect(await screen.findByText(/Someone else saved this dashboard/)).toBeInTheDocument();
    vi.mocked(api.getDashboard).mockResolvedValue({ ...stored, name: "Theirs", version: 5 });
    click("Load the newest version");
    await waitFor(() => expect(screen.getByLabelText("Dashboard name")).toHaveValue("Theirs"));
    click("Remove First");
    click("Save");
    await waitFor(() =>
      expect(api.updateDashboard).toHaveBeenLastCalledWith(
        "test-token",
        "org-1",
        "dash-1",
        expect.objectContaining({ name: "Theirs", version: 5 }),
      ),
    );
  });

  it("adds a panel in three steps", async () => {
    open("/dash-1");
    fireEvent.click(await screen.findByRole("button", { name: "Edit" }));
    click("Add panel");
    const dialog = within(screen.getByRole("dialog", { name: "Add panel" }));
    expect(dialog.getByRole("button", { name: "Add panel" })).toBeDisabled();
    fireEvent.click(
      await dialog.findByRole("option", { name: "Temp, Heating app · heating.metrics" }),
    );
    fireEvent.click(dialog.getByRole("radio", { name: /A device group/ }));
    expect(dialog.getAllByText("Choose a group.").length).toBeGreaterThan(0);
    await dialog.findByRole("option", { name: "Hall A" });
    fireEvent.change(dialog.getByLabelText("Device group"), { target: { value: "grp-1" } });
    fireEvent.click(dialog.getByLabelText(/One line for all devices/));
    fireEvent.change(dialog.getByLabelText("How devices are combined"), {
      target: { value: "highest" },
    });
    fireEvent.change(dialog.getByLabelText("Title"), { target: { value: "Hall A" } });
    click("Add panel", dialog);
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    click("Save");
    await waitFor(() => expect(api.updateDashboard).toHaveBeenCalled());
    const added = vi.mocked(api.updateDashboard).mock.calls[0][3].panels[2];
    expect(added).toEqual({
      id: expect.stringMatching(/^[A-Za-z0-9-]{1,40}$/),
      title: "Hall A",
      type: "line",
      metrics: [temp],
      devices: { mode: "group", device_ids: [], device_group_id: "grp-1" },
      combine: true,
      aggregate: "highest",
      sort: "highest",
      unit: null,
      width: 1,
    });
  });

  it("a number shows one metric", async () => {
    open("/dash-1");
    fireEvent.click(await screen.findByRole("button", { name: "Edit" }));
    click("Edit First");
    const dialog = within(screen.getByRole("dialog", { name: "Edit panel" }));
    fireEvent.click(dialog.getByRole("radio", { name: /^Number/ }));
    fireEvent.click(await dialog.findByRole("option", { name: /^Temp/ }));
    expect(dialog.getByRole("radio", { name: /^Number/ })).toBeDisabled();
    expect(dialog.getByRole("radio", { name: /^Line/ })).toBeChecked();
  });

  it("deletes after a question", async () => {
    open("/dash-1");
    fireEvent.click(await screen.findByRole("button", { name: "Edit" }));
    click("Delete dashboard");
    await screen.findByRole("heading", { name: "Dashboards" });
    expect(api.deleteDashboard).toHaveBeenCalledWith("test-token", "org-1", "dash-1");
  });

  it("is not offered to viewers", async () => {
    role.current = "viewer";
    open("/dash-1?edit=1");
    await screen.findByRole("heading", { name: "Heating" });
    expect(screen.queryByRole("button", { name: "Edit" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Save" })).not.toBeInTheDocument();
  });
});

describe("a new dashboard", () => {
  it("starts from a device, with its app's metrics suggested first", async () => {
    open("?new=1&device=dev-1");
    const dialog = within(await screen.findByRole("dialog", { name: "New dashboard" }));
    await waitFor(() => expect(dialog.getByLabelText("Name")).toHaveValue("Heating app"));
    fireEvent.click(dialog.getByRole("button", { name: "Remove CPU usage" }));
    click("Create dashboard", dialog);
    await waitFor(() => expect(api.createDashboard).toHaveBeenCalled());
    const body = vi.mocked(api.createDashboard).mock.calls[0][2];
    expect(body.name).toBe("Heating app");
    expect(body.default_device_id).toBe("dev-1");
    expect(body.panels.map((p) => [p.metrics, p.devices.mode])).toEqual([[[temp], "dashboard"]]);
  });

  it("starts from a group, with the devices that stand out first", async () => {
    open("?new=1");
    fireEvent.click(await screen.findByRole("radio", { name: "Device group" }));
    await screen.findByRole("option", { name: "Hall A" });
    fireEvent.change(screen.getByRole("combobox", { name: /group/ }), {
      target: { value: "grp-1" },
    });
    await waitFor(() => expect(screen.getByLabelText("Name")).toHaveValue("Heating app"));
    expect(api.listMetrics).toHaveBeenLastCalledWith(
      "test-token",
      "org-1",
      expect.objectContaining({ groupId: "grp-1", deviceId: null }),
    );
    click("Create dashboard");
    await waitFor(() => expect(api.createDashboard).toHaveBeenCalled());
    const body = vi.mocked(api.createDashboard).mock.calls[0][2];
    expect(body.default_device_group_id).toBe("grp-1");
    expect(body.default_device_id).toBeNull();
    expect(body.panels.map((p) => [p.type, p.devices.mode])).toEqual([
      ["table", "dashboard"],
      ["line", "dashboard"],
      ["line", "dashboard"],
    ]);
  });

  it("starts with device health on a device", async () => {
    open("?new=1");
    fireEvent.click(await screen.findByRole("radio", { name: /Device health/ }));
    click("Create dashboard");
    await waitFor(() => expect(api.createDashboard).toHaveBeenCalled());
    const body = vi.mocked(api.createDashboard).mock.calls[0][2];
    expect(body.name).toBe("Device health");
    expect(body.default_device_id).toBe("dev-1");
    expect(new Set(body.panels.map((p) => p.id)).size).toBe(body.panels.length);
    // Disk use is stored once a day: it belongs in the table, never in a line.
    const disk = body.panels.filter((p) => p.metrics.some((m) => m.name === "disk_percent"));
    expect(disk.map((p) => p.type)).toEqual(["table"]);
  });

  it("does not open after its dialog was closed", async () => {
    let finish = () => {};
    vi.mocked(api.createDashboard).mockImplementationOnce(
      (_t, _o, body) =>
        new Promise((resolve) => {
          finish = () => resolve({ ...stored, ...body });
        }),
    );
    open("?new=1");
    const dialog = within(await screen.findByRole("dialog"));
    fireEvent.click(dialog.getByRole("radio", { name: /^Empty/ }));
    fireEvent.change(dialog.getByLabelText("Name"), { target: { value: "Late" } });
    click("Create dashboard", dialog);
    await waitFor(() => expect(api.createDashboard).toHaveBeenCalled());
    click("Cancel", dialog);
    const lists = vi.mocked(api.listDashboards).mock.calls.length;
    finish();
    await waitFor(() =>
      expect(vi.mocked(api.listDashboards).mock.calls.length).toBeGreaterThan(lists),
    );
    expect(api.getDashboard).not.toHaveBeenCalled();
  });

  it("starts empty, ready to edit", async () => {
    vi.mocked(api.getDashboard).mockResolvedValue({ ...stored, panels: [] });
    open("?new=1");
    fireEvent.click(await screen.findByRole("radio", { name: /Empty/ }));
    const create = screen.getByRole("button", { name: "Create dashboard" });
    expect(create).toBeDisabled();
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Mine" } });
    fireEvent.click(create);
    expect(await screen.findByLabelText("Dashboard name")).toBeInTheDocument();
    click("Add panel");
    expect(screen.getByRole("dialog", { name: "Add panel" })).toBeInTheDocument();
  });

  it("is not offered to viewers", async () => {
    role.current = "viewer";
    open("?new=1");
    expect(await screen.findByText(/Ask an administrator/)).toBeInTheDocument();
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });
});
