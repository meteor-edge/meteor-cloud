import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";

import { getMyAccess } from "@/api/access";
import { getDevice } from "@/api/fleet";
import { getOrganization } from "@/api/organizations";
import type { Device } from "@/api/fleet/types";
import { DeviceDetailPage } from "@/pages/fleet/DeviceDetailPage";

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

vi.mock("@/api/access", () => ({
  getMyAccess: vi.fn(async () => ({
    organizations: [{ organization_id: "org-1", permissions: ["device.logs"] }],
  })),
}));

const device: Device = {
  id: "dev-1",
  organization_id: "org-1",
  name: "edge-01",
  public_id: "k7m2x",
  device_type_id: null,
  device_group_id: null,
  is_enabled: true,
  status: "online",
  mac_addresses: [],
  hostname: "edge-01.local",
  os_name: null,
  os_version: null,
  kernel_version: null,
  architecture: null,
  cpu_model: "ARM Cortex-A76",
  cpu_cores: 4,
  memory_mb: 3795,
  local_ip: "192.168.1.20",
  agent_version: "0.3.4",
  serial_number: "10000000abcd1234",
  labels: {},
  metadata: {},
  credential_prefix: null,
  last_seen_at: null,
  registered_at: null,
  created_at: "2026-10-26T09:00:00Z",
  updated_at: "2026-10-26T09:00:00Z",
  mqtt_configured: false,
  mqtt_status: null,
  mqtt_status_at: null,
  mqtt_metrics: null,
  mqtt_metrics_at: null,
};

vi.mock("@/api/fleet", async () => {
  const actual = await vi.importActual<typeof import("@/api/fleet")>("@/api/fleet");
  return {
    ...actual,
    getDevice: vi.fn(async () => device),
    listDeviceTypes: vi.fn(async () => []),
    listDeviceGroups: vi.fn(async () => []),
    getLogSources: vi.fn(),
  };
});

// The panels make their own requests; only the Logs window matters here.
vi.mock("@/components/fleet/DeviceSoftwarePanel", () => ({ DeviceSoftwarePanel: () => null }));
vi.mock("@/components/fleet/DeviceEndpointsPanel", () => ({ DeviceEndpointsPanel: () => null }));
vi.mock("@/components/fleet/DeviceNetworkPanel", () => ({ DeviceNetworkPanel: () => null }));
vi.mock("@/components/fleet/DeviceTelemetryCharts", () => ({
  DeviceTelemetryCharts: () => <p>telemetry history</p>,
}));
vi.mock("@/components/fleet/DeviceHistoryPanels", () => ({
  DeploymentHistoryPanel: () => null,
  DeviceAppsPanel: () => <p>device apps</p>,
  DeviceLogHistory: () => null,
}));
vi.mock("@/components/fleet/AgentModulesPanel", () => ({
  AgentModulesPanel: () => <p>agent modules</p>,
}));
vi.mock("@/components/fleet/DeviceUplinkPanel", () => ({
  DeviceUplinkPanel: () => <p>uplink panel</p>,
}));
vi.mock("@/components/fleet/DeviceWifiPanel", () => ({ DeviceWifiPanel: () => <p>wifi panel</p> }));
vi.mock("@/components/fleet/DeviceStorageCard", () => ({
  DeviceStorageCard: () => <p>storage card</p>,
}));
vi.mock("@/components/fleet/DeviceMqttTester", () => ({ DeviceMqttTester: () => null }));
vi.mock("@/components/fleet/DeviceLogs", () => ({
  DeviceLogs: ({
    only,
  }: {
    only?: (source: { kind: string; name: string; project?: string }) => boolean;
  }) => (
    <p>
      logs window
      {only
        ? ` ${String(only({ kind: "docker", name: "webapp" }))} ${String(only({ kind: "docker", name: "other", project: "shop" }))}`
        : ""}
    </p>
  ),
}));

const asOperator = { id: "org-1", name: "Acme", current_user_role: "operator" } as never;
const asViewer = { id: "org-1", name: "Acme", current_user_role: "viewer" } as never;

function renderPage(path = "/organizations/org-1/devices/dev-1") {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route
            path="/organizations/:organizationId/devices/:deviceId"
            element={<DeviceDetailPage />}
          />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("DeviceDetailPage logs", () => {
  it("shows serial, CPU, and local IP on the overview", async () => {
    renderPage();

    expect(await screen.findByText("10000000abcd1234")).toBeInTheDocument();
    expect(screen.getByText("ARM Cortex-A76")).toBeInTheDocument();
    expect(screen.getByText("192.168.1.20")).toBeInTheDocument();
    expect(screen.getByText("Local IP")).toBeInTheDocument();
    expect(screen.getByText("Agent version")).toBeInTheDocument();
    expect(screen.getByText("0.3.4")).toBeInTheDocument();
  });

  it("puts agent modules after telemetry and apps on the overview", async () => {
    renderPage();

    const history = await screen.findByText("telemetry history");
    const apps = screen.getByText("device apps");
    const modules = screen.getByText("agent modules");
    expect(history.compareDocumentPosition(apps) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(apps.compareDocumentPosition(modules) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it("reloads the device", async () => {
    renderPage();
    expect(await screen.findByText("edge-01")).toBeInTheDocument();
    const before = vi.mocked(getDevice).mock.calls.length;
    fireEvent.click(screen.getByRole("button", { name: "Refresh device" }));
    await waitFor(() => expect(vi.mocked(getDevice).mock.calls.length).toBeGreaterThan(before));
  });

  it("opens logs from the Access tab only when the user asks", async () => {
    renderPage();

    expect(screen.queryByRole("button", { name: "Open logs" })).not.toBeInTheDocument();
    fireEvent.click(await screen.findByRole("tab", { name: "Access" }));
    const open = await screen.findByRole("button", { name: "Open logs" });
    expect(screen.queryByText("logs window")).not.toBeInTheDocument();

    fireEvent.click(open);
    expect(screen.getByText("logs window")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Close logs" }));
    expect(screen.queryByText("logs window")).not.toBeInTheDocument();
  });

  it("opens logs directly from a ?tab=logs link", async () => {
    renderPage("/organizations/org-1/devices/dev-1?tab=logs");

    expect(await screen.findByText("logs window")).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "Access" })).toHaveAttribute("aria-selected", "true");
  });

  it("opens one workload's logs from a View logs link", async () => {
    renderPage(
      "/organizations/org-1/devices/dev-1?tab=logs&kind=docker&workload=webapp#device-logs",
    );

    expect(await screen.findByText("logs window true false")).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "Access" })).toHaveAttribute("aria-selected", "true");
  });
});

describe("DeviceDetailPage network", () => {
  it("hides the device's connection from users without device.network", async () => {
    renderPage();
    fireEvent.click(await screen.findByRole("tab", { name: "Network" }));
    expect(await screen.findByText("WireGuard network")).toBeInTheDocument();
    expect(screen.queryByText("uplink panel")).not.toBeInTheDocument();
  });

  it("shows it to users with device.network", async () => {
    vi.mocked(getMyAccess).mockResolvedValueOnce({
      organizations: [{ organization_id: "org-1", permissions: ["device.network"] }],
    } as Awaited<ReturnType<typeof getMyAccess>>);
    renderPage();
    fireEvent.click(await screen.findByRole("tab", { name: "Network" }));
    expect(await screen.findByText("uplink panel")).toBeInTheDocument();
    // Settings shows the link in use next to the Wi-Fi it can change.
    fireEvent.click(screen.getByRole("tab", { name: "Settings" }));
    expect(await screen.findByText("uplink panel")).toBeInTheDocument();
    expect(screen.getByText("wifi panel")).toBeInTheDocument();
  });

  it("shows the Storage card under Settings, not on the overview, also to viewers", async () => {
    vi.mocked(getOrganization).mockResolvedValue(asViewer);
    vi.mocked(getDevice).mockResolvedValue({
      ...device,
      mqtt_metrics: { disk_total_bytes: 100, disk_used_bytes: 40, storage_images_bytes: 10 },
    });
    try {
      renderPage();
      expect(await screen.findByText("device apps")).toBeInTheDocument();
      expect(screen.queryByText("storage card")).not.toBeInTheDocument();
      fireEvent.click(await screen.findByRole("tab", { name: "Settings" }));
      expect(await screen.findByText("storage card")).toBeInTheDocument();
    } finally {
      vi.mocked(getDevice).mockResolvedValue(device);
      vi.mocked(getOrganization).mockResolvedValue(asOperator);
    }
  });

  it("gives a viewer no Settings tab when the device does not measure its disk", async () => {
    vi.mocked(getOrganization).mockResolvedValue(asViewer);
    try {
      renderPage();
      expect(await screen.findByText("device apps")).toBeInTheDocument();
      expect(screen.queryByRole("tab", { name: "Settings" })).not.toBeInTheDocument();
    } finally {
      vi.mocked(getOrganization).mockResolvedValue(asOperator);
    }
  });
});
