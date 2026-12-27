import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { SoftwareDetailPage } from "@/pages/fleet/SoftwareDetailPage";

vi.mock("@/auth/AuthContext", () => ({ useAuth: () => ({ token: "t" }) }));
vi.mock("@/api/organizations", () => ({
  getOrganization: vi.fn().mockResolvedValue({ current_user_role: "operator" }),
}));
vi.mock("@/api/access", () => ({ getMyAccess: vi.fn() }));
vi.mock("@/components/fleet/DeviceLogs", () => ({
  DeviceLogs: ({ only }: { only: (s: object) => boolean }) => (
    <p>
      logs {String(only({ kind: "docker", name: "shop-web-1", project: "shop" }))}{" "}
      {String(only({ kind: "docker", name: "other-1", project: "other" }))}
    </p>
  ),
}));
vi.mock("@/api/fleet", async () => ({
  ...(await vi.importActual<typeof import("@/api/fleet")>("@/api/fleet")),
  getDevice: vi.fn(),
  getDeviceSoftware: vi.fn(),
  listEndpoints: vi.fn(),
  listSoftwareActions: vi.fn(),
  orderSoftwareAction: vi.fn(),
  getSoftwareHistory: vi.fn(),
}));

import { getMyAccess } from "@/api/access";
import {
  getDevice,
  getDeviceSoftware,
  getSoftwareHistory,
  listEndpoints,
  listSoftwareActions,
  orderSoftwareAction,
  type DeviceSoftwareDetail,
} from "@/api/fleet";
import { ApiError } from "@/api/http";

function container(service: string, running = true) {
  return {
    id: service,
    name: `shop-${service}-1`,
    metric: `shop-${service}-1`,
    service,
    release: "",
    state: running ? "running" : "exited",
    running,
    health: "",
    restarts: 2,
    exit_code: 0,
    oom_killed: false,
    created_at: new Date(Date.now() - 2 * 86_400_000).toISOString(),
    started_at: new Date(Date.now() - 3 * 3_600_000).toISOString(),
    size_rw: 4096,
    finished_at: "0001-01-01T00:00:00Z",
    image: "nginx:1",
    image_id: "sha256:1",
    ports: [{ host_ip: "0.0.0.0", host_port: "8080", container: "80/tcp" }],
    mounts: [],
    networks: ["shop_default"],
    restart_policy: "always",
    memory_limit: 64 * 1024 * 1024,
    nano_cpus: 0,
    stats: running
      ? {
          cpu_percent: 12.5,
          memory_bytes: 32 * 1024 * 1024,
          memory_percent: 50,
          net_rx_bytes: 1024,
          net_tx_bytes: 2048,
          block_read_bytes: 0,
          block_write_bytes: 0,
          pids: 3,
        }
      : null,
  };
}

function detail(overrides: Partial<DeviceSoftwareDetail> = {}): DeviceSoftwareDetail {
  return {
    id: "sw-1",
    organization_id: "org-1",
    device_id: "dev-1",
    workload_key: "shop",
    kind: "docker_compose",
    desired_deployment_id: "dep-1",
    desired_revision: 1,
    desired_spec: {},
    desired: {
      deployment_id: "dep-1",
      deployment_name: null,
      artifact_id: "art-1",
      name: "shop",
      version: "2.0",
      kind: "docker_compose",
    },
    installed_deployment_id: "dep-1",
    installed_version: "2.0",
    installed: {
      deployment_id: "dep-1",
      deployment_name: null,
      artifact_id: "art-1",
      name: "shop",
      version: "2.0",
      kind: "docker_compose",
    },
    health: "healthy",
    sync_status: "in_sync",
    progress_percent: 100,
    attempt_count: 1,
    last_error: null,
    stopped_by_user: false,
    reported_at: null,
    created_at: "2026-11-24T10:00:00Z",
    updated_at: "2026-11-24T10:00:00Z",
    snapshot: {
      workload_key: "shop",
      kind: "docker_compose",
      taken_at: "2026-11-24T10:00:00Z",
      managed: true,
      note: "",
      truncated: false,
      stopped_services: [],
      containers: [container("web"), container("db")],
      images: [],
      volumes: [{ name: "shop_data", driver: "local", size: 2048 }],
      networks: [
        {
          name: "shop_default",
          driver: "bridge",
          scope: "local",
          internal: false,
          subnets: ["172.20.0.0/16"],
          gateways: ["172.20.0.1"],
        },
      ],
      disk: {
        taken_at: "2026-11-24T10:00:00Z",
        items: [{ type: "Images", total: 3, active: 1, size: 4096, reclaimable: 1024 }],
      },
      unit: null,
    },
    snapshot_at: new Date().toISOString(),
    supported_actions: ["workload_restart", "workload_snapshot", "workload_start", "workload_stop"],
    can_manage: true,
    ...overrides,
  };
}

function renderPage() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={["/organizations/org-1/devices/dev-1/software/sw-1"]}>
        <Routes>
          <Route
            path="organizations/:organizationId/devices/:deviceId/software/:softwareId"
            element={<SoftwareDetailPage />}
          />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

const openTab = (name: string) => fireEvent.click(screen.getByRole("tab", { name }));
const button = (name: string) => screen.queryByRole("button", { name });

describe("SoftwareDetailPage", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(getMyAccess).mockResolvedValue({
      organizations: [{ organization_id: "org-1", permissions: ["device.logs"] }],
    } as never);
    vi.mocked(getDevice).mockResolvedValue({
      name: "kiosk",
      status: "online",
    } as never);
    vi.mocked(getDeviceSoftware).mockResolvedValue(detail());
    vi.mocked(listEndpoints).mockResolvedValue([]);
    vi.mocked(listSoftwareActions).mockResolvedValue([]);
    vi.mocked(orderSoftwareAction).mockResolvedValue({} as never);
    window.confirm = vi.fn(() => true);
  });

  it("links the Deploy it came from, for rollback or uninstall", async () => {
    renderPage();
    expect(await screen.findByRole("link", { name: "Deploy shop 2.0" })).toHaveAttribute(
      "href",
      "/organizations/org-1/deployments/dep-1",
    );
  });

  it("also links the Deploy the device still runs", async () => {
    vi.mocked(getDeviceSoftware).mockResolvedValue(
      detail({
        desired_deployment_id: "dep-2",
        desired: { ...detail().desired!, deployment_id: "dep-2", deployment_name: "Shop v3" },
      }),
    );
    renderPage();
    expect(await screen.findByRole("link", { name: "Deploy Shop v3" })).toHaveAttribute(
      "href",
      "/organizations/org-1/deployments/dep-2",
    );
    expect(screen.getByRole("link", { name: "Deploy shop 2.0" })).toHaveAttribute(
      "href",
      "/organizations/org-1/deployments/dep-1",
    );
  });

  it("shows the public URL when this workload has one", async () => {
    vi.mocked(listEndpoints).mockResolvedValue([
      {
        id: "ep-1",
        organization_id: "org-1",
        device_id: "dev-1",
        deployment_id: "dep-1",
        device_software_id: "sw-1",
        workload_key: "shop",
        hostname: "shop.kiosk.acme.example.com",
        protocol: "http",
        port: 8080,
        enabled: true,
        availability: "ready",
        public_url: "https://shop.kiosk.acme.example.com",
        upstream_url: null,
        created_at: "2026-11-24T10:00:00Z",
        updated_at: "2026-11-24T10:00:00Z",
      },
      {
        id: "ep-2",
        organization_id: "org-1",
        device_id: "dev-1",
        deployment_id: null,
        device_software_id: "other",
        workload_key: "other",
        hostname: "other.example.com",
        protocol: "http",
        port: 80,
        enabled: true,
        availability: "ready",
        public_url: "https://other.example.com",
        upstream_url: null,
        created_at: "2026-11-24T10:00:00Z",
        updated_at: "2026-11-24T10:00:00Z",
      },
    ]);
    renderPage();
    const link = await screen.findByRole("link", { name: "https://shop.kiosk.acme.example.com" });
    expect(link).toHaveAttribute("href", "https://shop.kiosk.acme.example.com");
    expect(
      screen.queryByRole("link", { name: "https://other.example.com" }),
    ).not.toBeInTheDocument();
  });

  it("shows services and volumes and stops one service after asking", async () => {
    renderPage();
    expect(await screen.findByRole("cell", { name: "shop-web-1" })).toBeInTheDocument();
    expect(screen.getByText("shop_data")).toBeInTheDocument();
    expect(screen.getAllByText("8080 → 80/tcp")).toHaveLength(4);
    fireEvent.click(screen.getAllByRole("button", { name: "Stop service" })[0]);
    expect(window.confirm).toHaveBeenCalledWith(expect.stringContaining("Stop web?"));
    await waitFor(() =>
      expect(orderSoftwareAction).toHaveBeenCalledWith("t", "org-1", "dev-1", "sw-1", {
        kind: "workload_stop",
        service: "web",
      }),
    );
  });

  it("shows what the software uses", async () => {
    renderPage();
    expect(await screen.findByText("25.0%")).toBeInTheDocument(); // both containers
    const memory = screen.getAllByRole("meter", { name: "Memory" });
    expect(memory[0]).toHaveAttribute("aria-valuenow", "50");
    expect(screen.getByText(/172\.20\.0\.0\/16/)).toBeInTheDocument();
    expect(screen.getByText("1 of 3")).toBeInTheDocument();
    expect(screen.getByText(/reclaimable, as Docker/)).toBeInTheDocument();
  });

  it("lists containers like docker ps", async () => {
    const snapshot = detail().snapshot!;
    const stopped = {
      ...container("job", false),
      exit_code: 3,
      finished_at: new Date(Date.now() - 3_600_000).toISOString(),
    };
    vi.mocked(getDeviceSoftware).mockResolvedValue(
      detail({
        snapshot: {
          ...snapshot,
          containers: [{ ...container("web"), health: "healthy" }, stopped],
        },
      }),
    );
    const view = renderPage();
    expect(await screen.findByText(/^Up 3 h.*\(healthy\)$/)).toBeInTheDocument();
    expect(screen.getByText(/^Exited \(3\) 1 h.* ago$/)).toBeInTheDocument();
    expect(screen.getAllByText("4.0 KB").length).toBeGreaterThanOrEqual(2);
    view.unmount();
    // Offline: nobody knows how long it has been up.
    vi.mocked(getDevice).mockResolvedValue({ name: "kiosk", status: "offline" } as never);
    renderPage();
    expect(await screen.findByText("Up (healthy)")).toBeInTheDocument();
  });

  it("says when the device does not count memory", async () => {
    const snapshot = detail().snapshot!;
    vi.mocked(getDeviceSoftware).mockResolvedValue(
      detail({
        snapshot: {
          ...snapshot,
          containers: snapshot.containers.map((c) => ({
            ...c,
            stats: { ...c.stats!, memory_bytes: 0, memory_percent: 0 },
          })),
        },
      }),
    );
    renderPage();
    expect(await screen.findAllByText("Not measured on this device")).toHaveLength(2);
    expect(screen.getAllByRole("cell", { name: "Not measured" })).toHaveLength(2);
    expect(screen.queryByRole("meter", { name: "Memory" })).toBeNull();
  });

  it("works with a snapshot without readings", async () => {
    const snapshot = detail().snapshot!;
    vi.mocked(getDeviceSoftware).mockResolvedValue(
      detail({
        snapshot: {
          ...snapshot,
          disk: null,
          volumes: [{ name: "shop_data", driver: "local", size: null }],
          containers: snapshot.containers.map((c) => ({ ...c, stats: null })),
        },
      }),
    );
    renderPage();
    expect(await screen.findByText("shop_data")).toBeInTheDocument();
    expect(screen.queryByText("Resources")).toBeNull();
  });

  it("does nothing when the question is declined", async () => {
    window.confirm = vi.fn(() => false);
    renderPage();
    fireEvent.click(await screen.findByRole("button", { name: "Restart" }));
    expect(orderSoftwareAction).not.toHaveBeenCalled();
  });

  it("shows why an order was refused", async () => {
    vi.mocked(orderSoftwareAction).mockRejectedValue(
      new ApiError(429, "too_many_software_actions", "Try again shortly."),
    );
    renderPage();
    fireEvent.click(await screen.findByRole("button", { name: "Restart" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Try again shortly.");
  });

  it.each([
    ["no permission", { can_manage: false }],
    ["an older agent", { supported_actions: [] }],
    [
      "a workload the device would refuse",
      { snapshot: { ...detail().snapshot!, managed: false, note: "Deploy again to enable." } },
    ],
  ])("has no buttons with %s", async (_, overrides) => {
    vi.mocked(getDeviceSoftware).mockResolvedValue(detail(overrides));
    renderPage();
    await screen.findByRole("cell", { name: "shop-web-1" });
    for (const name of ["Restart", "Stop", "Start", "Stop service"]) {
      expect(button(name)).toBeNull();
    }
  });

  it("offers Start for stopped software", async () => {
    vi.mocked(getDeviceSoftware).mockResolvedValue(
      detail({ stopped_by_user: true, health: "unknown" }),
    );
    renderPage();
    expect(await screen.findByText("Stopped by user")).toBeInTheDocument();
    expect(button("Stop")).toBeNull();
    // All of it starts again, not one service.
    expect(button("Start service")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Start" }));
    await waitFor(() =>
      expect(orderSoftwareAction).toHaveBeenCalledWith("t", "org-1", "dev-1", "sw-1", {
        kind: "workload_start",
      }),
    );
    expect(window.confirm).not.toHaveBeenCalled();
  });

  it("shows only this workload's logs, and no tab without the permission", async () => {
    const view = renderPage();
    await screen.findByRole("cell", { name: "shop-web-1" });
    openTab("Logs");
    expect(screen.getByText("logs true false")).toBeInTheDocument();
    view.unmount();
    vi.mocked(getMyAccess).mockResolvedValue({
      organizations: [{ organization_id: "org-1", permissions: [] }],
    } as never);
    renderPage();
    await screen.findByRole("cell", { name: "shop-web-1" });
    await waitFor(() => expect(screen.queryByRole("tab", { name: "Logs" })).toBeNull());
  });

  it("lists activity and says what is waiting", async () => {
    vi.mocked(listSoftwareActions).mockResolvedValue([
      {
        id: "a-1",
        kind: "workload_restart",
        state: "sent",
        service: "web",
        last_error: null,
        requested_by: "owner@example.com",
        created_at: "2026-11-24T10:00:00Z",
        sent_at: null,
        reported_at: null,
      },
    ]);
    renderPage();
    expect(await screen.findByText("Restart web: running")).toBeInTheDocument();
    openTab("Activity");
    expect(screen.getByText("owner@example.com")).toBeInTheDocument();
  });

  it("shows health history, and says when the data plane is missing", async () => {
    vi.mocked(getSoftwareHistory).mockResolvedValue({
      software_id: "sw-1",
      range: "24h",
      start: "2026-11-23T10:00:00Z",
      end: "2026-11-24T10:00:00Z",
      healthy_percent: 75,
      segments: [
        { start: "2026-11-23T10:00:00Z", end: "2026-11-24T04:00:00Z", status: "healthy" },
        { start: "2026-11-24T04:00:00Z", end: "2026-11-24T10:00:00Z", status: "unhealthy" },
      ],
      changes: [{ t: "2026-11-24T04:00:00Z", status: "unhealthy", reason: "exit 1" }],
      events: [],
      deployments: [],
      bucket_seconds: 900,
      series: [
        {
          name: "shop-web-1.mem",
          points: [
            { t: "2026-11-24T03:00:00Z", avg: 52428800, min: 52428800, max: 52428800, count: 1 },
          ],
        },
      ],
    });
    const view = renderPage();
    await screen.findByRole("cell", { name: "shop-web-1" });
    openTab("Health");
    expect(await screen.findByText("75.0% healthy")).toBeInTheDocument();
    expect(screen.getByText("exit 1")).toBeInTheDocument();
    expect(screen.getByText("shop-web-1 memory")).toBeInTheDocument();
    expect(screen.getAllByText(/50\.0 MiB/).length).toBeGreaterThan(0);
    view.unmount();

    vi.mocked(getSoftwareHistory).mockRejectedValue(
      new ApiError(503, "telemetry_unavailable", "off"),
    );
    renderPage();
    await screen.findByRole("cell", { name: "shop-web-1" });
    openTab("Health");
    expect(await screen.findByText(/History is not enabled/)).toBeInTheDocument();
  });
});
