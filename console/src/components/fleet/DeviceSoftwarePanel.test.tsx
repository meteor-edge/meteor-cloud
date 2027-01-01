import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { ApplicationEndpoint, DeviceSoftware } from "@/api/fleet";
import { DeviceSoftwarePanel } from "@/components/fleet/DeviceSoftwarePanel";

vi.mock("@/api/fleet", async () => {
  const actual = await vi.importActual<typeof import("@/api/fleet")>("@/api/fleet");
  return {
    ...actual,
    listDeviceSoftware: vi.fn(),
    getGroupAppsOfDevice: vi.fn(),
    installDeviceGroupApp: vi.fn(),
    listEndpoints: vi.fn(),
    listArtifactPackages: vi.fn(),
    previewRollback: vi.fn(),
    rollbackDeployment: vi.fn(),
    previewUninstall: vi.fn(),
    uninstallDeployment: vi.fn(),
  };
});

vi.mock("@/api/hub", async () => ({
  ...(await vi.importActual<typeof import("@/api/hub")>("@/api/hub")),
  listHubApps: vi.fn(),
  listHubInstalled: vi.fn(),
  updateHubApp: vi.fn(),
}));

import {
  getGroupAppsOfDevice,
  installDeviceGroupApp,
  listArtifactPackages,
  listDeviceSoftware,
  listEndpoints,
  previewRollback,
  previewUninstall,
  rollbackDeployment,
  uninstallDeployment,
} from "@/api/fleet";
import { listHubApps, listHubInstalled, updateHubApp } from "@/api/hub";

const listMock = vi.mocked(listDeviceSoftware);
const endpointsMock = vi.mocked(listEndpoints);

function renderPanel(props: Partial<Parameters<typeof DeviceSoftwarePanel>[0]> = {}) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <DeviceSoftwarePanel token="t" organizationId="org-1" deviceId="dev-1" {...props} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

function inSyncRow(overrides: Partial<DeviceSoftware> = {}): DeviceSoftware {
  return {
    id: "sw-1",
    organization_id: "org-1",
    device_id: "dev-1",
    workload_key: "app",
    kind: "docker",
    desired_deployment_id: "dep-1",
    desired_revision: 1,
    desired_spec: {},
    desired: {
      deployment_id: "dep-1",
      deployment_name: null,
      artifact_id: "art-1",
      name: "app",
      version: "2.0",
      kind: "docker",
    },
    installed_deployment_id: "dep-1",
    installed_version: "2.0",
    installed: {
      deployment_id: "dep-1",
      deployment_name: null,
      artifact_id: "art-1",
      name: "app",
      version: "2.0",
      kind: "docker",
    },
    health: "healthy",
    sync_status: "in_sync",
    progress_percent: 100,
    attempt_count: 1,
    last_error: null,
    reported_at: new Date(Date.now() - 5_000).toISOString(),
    created_at: "2026-10-16T12:00:00Z",
    updated_at: "2026-10-16T12:00:00Z",
    ...overrides,
  };
}

function endpoint(overrides: Partial<ApplicationEndpoint> = {}): ApplicationEndpoint {
  return {
    id: "ep-1",
    organization_id: "org-1",
    device_id: "dev-1",
    deployment_id: null,
    device_software_id: null,
    workload_key: "app",
    hostname: "shop.acme.example.com",
    protocol: "http",
    port: 80,
    enabled: true,
    availability: "ready",
    public_url: "https://shop.acme.example.com",
    upstream_url: null,
    created_at: "2026-10-16T12:00:00Z",
    updated_at: "2026-10-16T12:00:00Z",
    ...overrides,
  };
}

describe("DeviceSoftwarePanel", () => {
  beforeEach(() => {
    listMock.mockReset();
    endpointsMock.mockReset();
    endpointsMock.mockResolvedValue([]);
    vi.mocked(getGroupAppsOfDevice).mockResolvedValue(null);
    vi.mocked(installDeviceGroupApp).mockReset();
    vi.mocked(listHubInstalled).mockResolvedValue([]);
    vi.mocked(listHubApps).mockResolvedValue([
      { slug: "nodered", title: "Node-RED", summary: "Flows", version: "5.0-2", icon: "data:," },
      { slug: "uptime", title: "Uptime Kuma", summary: "Checks", version: "2.0-1", icon: "data:," },
      { slug: "mosquitto", title: "Local broker", summary: "", hidden: true, version: "1-1" },
    ] as never);
  });

  it("links to the app when its address is available", async () => {
    listMock.mockResolvedValue([inSyncRow()]);
    endpointsMock.mockResolvedValue([endpoint()]);
    renderPanel();
    const link = await screen.findByRole("link", { name: "shop.acme.example.com" });
    expect(link).toHaveAttribute("href", "https://shop.acme.example.com");
    expect(link).toHaveAttribute("target", "_blank");
  });

  it("matches an address by software row when it has no workload key", async () => {
    listMock.mockResolvedValue([inSyncRow()]);
    endpointsMock.mockResolvedValue([endpoint({ workload_key: null, device_software_id: "sw-1" })]);
    renderPanel();
    expect(await screen.findByRole("link", { name: "shop.acme.example.com" })).toBeInTheDocument();
  });

  it.each([
    ["not ready", { availability: "offline" }],
    ["disabled", { enabled: false }],
    ["for another app", { workload_key: "other" }],
  ])("shows no link for an address that is %s", async (_label, overrides) => {
    listMock.mockResolvedValue([inSyncRow()]);
    endpointsMock.mockResolvedValue([endpoint(overrides)]);
    renderPanel();
    expect(await screen.findByRole("table")).toBeInTheDocument();
    await waitFor(() => expect(endpointsMock).toHaveBeenCalled());
    await new Promise((resolve) => setTimeout(resolve));
    expect(screen.queryByRole("link", { name: "shop.acme.example.com" })).not.toBeInTheDocument();
  });

  it("still lists software when addresses cannot be loaded", async () => {
    listMock.mockResolvedValue([inSyncRow()]);
    endpointsMock.mockRejectedValue(new Error("forbidden"));
    renderPanel();
    expect(await screen.findByRole("table")).toBeInTheDocument();
    expect(screen.getByText("app")).toBeInTheDocument();
  });

  it("shows empty state when no software is assigned", async () => {
    listMock.mockResolvedValue([]);
    renderPanel();
    expect(await screen.findByText("No apps on this device yet")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Deploy app" })).not.toBeInTheDocument();
  });

  it("lists own and MeteorHub apps under Deploy app", async () => {
    listMock.mockResolvedValue([]);
    vi.mocked(listHubInstalled).mockResolvedValue([{ app: "uptime", workload_key: "x" }] as never);
    vi.mocked(listArtifactPackages).mockImplementation(async (_t, _o, params) => {
      const items =
        params?.kind === "docker"
          ? [
              {
                name: "shop",
                kind: "docker",
                latest: { id: "art-9", version: "1.4", created_at: "2026-10-16T12:00:00Z" },
              },
            ]
          : [];
      return { items, total: items.length, page: 1, page_size: 20 } as never;
    });
    renderPanel({ canDeploy: true, canInstallHub: true, canCreateApp: true });
    fireEvent.click(await screen.findByRole("button", { name: "Deploy app" }));
    expect(await screen.findByRole("link", { name: /shop/ })).toHaveAttribute(
      "href",
      "/organizations/org-1/deployments?deploy=1&artifact_id=art-9&device_id=dev-1",
    );
    expect(await screen.findByRole("button", { name: /Node-RED/ })).toBeEnabled();
    expect(screen.getByRole("button", { name: /Uptime Kuma.*Installed/ })).toBeDisabled();
    expect(screen.queryByText("Local broker")).not.toBeInTheDocument();
    expect(screen.getByRole("link", { name: "New app" })).toHaveAttribute(
      "href",
      "/organizations/org-1/artifacts/new?device_id=dev-1",
    );

    fireEvent.change(screen.getByRole("searchbox"), { target: { value: "red" } });
    await waitFor(() =>
      expect(listArtifactPackages).toHaveBeenCalledWith("t", "org-1", {
        kind: "docker",
        device_id: "dev-1",
        search: "red",
        page_size: 20,
      }),
    );
    expect(screen.queryByRole("button", { name: /Uptime Kuma/ })).not.toBeInTheDocument();
  });

  it("shows no MeteorHub apps to who may not install them", async () => {
    listMock.mockResolvedValue([]);
    vi.mocked(listArtifactPackages).mockResolvedValue({ items: [], total: 0 } as never);
    renderPanel({ canDeploy: true });
    fireEvent.click(await screen.findByRole("button", { name: "Deploy app" }));
    expect(await screen.findByText("No apps yet.")).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "New app" })).not.toBeInTheDocument();
  });

  it("changes, rolls back and uninstalls an app on this device only", async () => {
    listMock.mockResolvedValue([inSyncRow({ has_previous: true })]);
    vi.mocked(previewRollback).mockResolvedValue({
      groups: [
        {
          previous_deployment_id: "dep-0",
          artifact: { name: "app", version: "1.0" },
          device_ids: ["dev-1"],
          device_names: ["kiosk"],
        },
      ],
      skipped: [],
      blocked_code: null,
      blocked_reason: null,
    } as never);
    vi.mocked(rollbackDeployment).mockResolvedValue({ deployments: [] } as never);
    vi.mocked(previewUninstall).mockResolvedValue({
      devices: [{ device_id: "dev-1", device_name: "kiosk" }],
      skipped: [],
      blocked_code: null,
      blocked_reason: null,
    } as never);
    vi.mocked(uninstallDeployment).mockResolvedValue({ devices: [], skipped: [] } as never);
    renderPanel({ canDeploy: true, canRollback: true, canUninstall: true });

    const more = await screen.findByRole("button", { name: "More actions for app" });
    fireEvent.click(more);
    expect(screen.getByRole("menuitem", { name: "Settings" })).toHaveAttribute(
      "href",
      "/organizations/org-1/deployments?deploy=1&artifact_id=art-1&device_id=dev-1&from=dep-1",
    );
    fireEvent.click(screen.getByRole("menuitem", { name: "Roll back" }));
    fireEvent.click(await screen.findByRole("button", { name: "Roll back 1 device" }));
    expect(await screen.findByText("Rolling app back.")).toBeInTheDocument();
    expect(rollbackDeployment).toHaveBeenCalledWith("t", "org-1", "dep-1", "dev-1");

    fireEvent.click(more);
    fireEvent.click(screen.getByRole("menuitem", { name: "Uninstall" }));
    fireEvent.click(await screen.findByRole("button", { name: "Uninstall from 1 device" }));
    expect(await screen.findByText("Uninstalling app.")).toBeInTheDocument();
    expect(uninstallDeployment).toHaveBeenCalledWith(
      "t",
      "org-1",
      "dep-1",
      false,
      ["dev-1"],
      "dev-1",
    );
  });

  it("offers only what the user may do and what the app has", async () => {
    listMock.mockResolvedValue([inSyncRow()]);
    renderPanel({ canDeploy: true, canRollback: true });
    fireEvent.click(await screen.findByRole("button", { name: "More actions for app" }));
    expect(screen.getAllByRole("menuitem").map((item) => item.textContent)).toEqual(["Settings"]);
    fireEvent.keyDown(screen.getByRole("menu"), { key: "Escape" });
    expect(screen.queryByRole("menu")).not.toBeInTheDocument();
  });

  it("only rolls back or uninstalls a systemd service from before they were removed", async () => {
    listMock.mockResolvedValue([
      inSyncRow({
        kind: "systemd",
        has_previous: true,
        newer: { artifact_id: "art-2", version: "2.0" },
      }),
    ]);
    vi.mocked(previewUninstall).mockResolvedValue({
      devices: [{ device_id: "dev-1", device_name: "kiosk" }],
      skipped: [],
      blocked_code: null,
      blocked_reason: null,
    } as never);
    renderPanel({ canDeploy: true, canRollback: true, canUninstall: true });
    fireEvent.click(await screen.findByRole("button", { name: "More actions for app" }));
    expect(screen.getAllByRole("menuitem").map((entry) => entry.textContent)).toEqual([
      "Roll back",
      "Uninstall",
    ]);
    expect(screen.queryByRole("link", { name: /^Update/ })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("menuitem", { name: "Uninstall" }));
    expect(await screen.findByText(/this cannot be undone/)).toBeInTheDocument();
    expect(screen.queryByText(/Deploy again to reinstall/)).not.toBeInTheDocument();
  });

  it("keeps the actions of an own app whose name starts with hub-", async () => {
    listMock.mockResolvedValue([inSyncRow({ workload_key: "hub-worker" })]);
    vi.mocked(listHubInstalled).mockResolvedValue([]);
    renderPanel({ canDeploy: true, canInstallHub: true, canUninstall: true });
    fireEvent.click(await screen.findByRole("button", { name: "More actions for hub-worker" }));
    expect(screen.getAllByRole("menuitem").map((entry) => entry.textContent)).toContain("Settings");
    // Tab leaves the menu from the row, not from the end of the page.
    fireEvent.keyDown(screen.getByRole("menu"), { key: "Tab" });
    expect(screen.queryByRole("menu")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "More actions for hub-worker" })).toHaveFocus();
  });

  it("changes a MeteorHub app through MeteorHub, and leaves its helpers alone", async () => {
    listMock.mockResolvedValue([
      inSyncRow({
        workload_key: "hub-nodered",
        newer: { artifact_id: "art-2", version: "5.0-2" },
        has_previous: true,
      }),
      inSyncRow({ id: "sw-2", workload_key: "hub-mosquitto" }),
    ]);
    const item = {
      app: "nodered",
      title: "Node-RED",
      version: "5.0-1",
      latest_version: "5.0-2",
      previous_version: "4.9-1",
      device_id: "dev-1",
      device_name: "kiosk",
      workload_key: "hub-nodered",
      deployment_id: "dep-1",
    };
    vi.mocked(listHubInstalled).mockResolvedValue([
      item,
      { ...item, app: "mosquitto", title: "Local broker", workload_key: "hub-mosquitto" },
    ] as never);
    vi.mocked(updateHubApp).mockResolvedValue({} as never);
    renderPanel({ canDeploy: true, canInstallHub: true, canRollback: true, canUninstall: true });
    fireEvent.click(await screen.findByRole("button", { name: "More actions for Node-RED" }));
    fireEvent.click(screen.getByRole("menuitem", { name: "Update to 5.0-2" }));
    expect(await screen.findByText("Updating Node-RED.")).toBeInTheDocument();
    expect(updateHubApp).toHaveBeenCalledWith("t", "org-1", "dev-1", "nodered");
    expect(screen.queryByRole("link", { name: /^Update/ })).not.toBeInTheDocument();
    expect(screen.getAllByRole("button", { name: /^More actions/ })).toHaveLength(1);
    fireEvent.click(screen.getByRole("button", { name: "More actions for Node-RED" }));
    expect(screen.getAllByRole("menuitem").map((entry) => entry.textContent)).toEqual([
      "Update to 5.0-2",
      "Settings",
      "Roll back",
      "Uninstall",
    ]);
  });

  it("says how far the install of a MeteorHub app is", async () => {
    listMock.mockResolvedValue([
      inSyncRow({
        workload_key: "hub-nodered",
        sync_status: "updating",
        health: "unknown",
        desired_deployment_id: "dep-9",
      }),
      // Its hub state is older than the row: this install failed meanwhile.
      inSyncRow({ id: "sw-2", workload_key: "hub-grafana", sync_status: "failed" }),
    ]);
    vi.mocked(listHubInstalled).mockResolvedValue([
      {
        app: "nodered",
        title: "Node-RED",
        workload_key: "hub-nodered",
        deployment_id: "dep-9",
        sync_status: "updating",
        phase: "verifying",
        health: "unknown",
        device_online: true,
      },
      {
        app: "grafana",
        title: "Grafana",
        workload_key: "hub-grafana",
        deployment_id: "dep-8",
        sync_status: "updating",
        phase: "downloading",
        health: "unknown",
        device_online: true,
      },
    ] as never);
    renderPanel({ canDeploy: true, canInstallHub: true });
    const state = await screen.findByText("Starting");
    expect(state.parentElement).toHaveAttribute(
      "title",
      expect.stringContaining("waits for the app to answer"),
    );
    expect(screen.queryByText("Downloading and starting")).not.toBeInTheDocument();
  });

  it("hides the deploy button above the table without deploy permission", async () => {
    listMock.mockResolvedValue([inSyncRow()]);
    renderPanel();
    expect(await screen.findByRole("table")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Deploy app" })).not.toBeInTheDocument();
  });

  it("lists desired vs installed software", async () => {
    listMock.mockResolvedValue([
      {
        id: "sw-1",
        organization_id: "org-1",
        device_id: "dev-1",
        workload_key: "camera-agent.service",
        kind: "systemd",
        desired_deployment_id: "dep-1",
        desired_revision: 1,
        desired_spec: {},
        desired: {
          deployment_id: "dep-1",
          deployment_name: null,
          artifact_id: "art-1",
          name: "camera-agent",
          version: "1.2.0",
          kind: "systemd",
        },
        installed_deployment_id: null,
        installed_version: null,
        installed: null,
        health: "unknown",
        sync_status: "pending",
        progress_percent: 0,
        attempt_count: 0,
        last_error: null,
        reported_at: null,
        created_at: "2026-10-16T12:00:00Z",
        updated_at: "2026-10-16T12:00:00Z",
      },
    ]);
    renderPanel();
    expect(await screen.findByText("camera-agent.service")).toBeInTheDocument();
    expect(screen.getByText("Pending")).toBeInTheDocument();
    // The version opens the Deploy it came with (no separate Deploy button).
    expect(screen.getByRole("link", { name: "v1.2.0" })).toHaveAttribute(
      "href",
      "/organizations/org-1/deployments/dep-1",
    );
  });

  it("shows updating progress percent", async () => {
    listMock.mockResolvedValue([
      {
        id: "sw-1",
        organization_id: "org-1",
        device_id: "dev-1",
        workload_key: "camera-agent.service",
        kind: "systemd",
        desired_deployment_id: "dep-1",
        desired_revision: 1,
        desired_spec: {},
        desired: {
          deployment_id: "dep-1",
          deployment_name: null,
          artifact_id: "art-1",
          name: "camera-agent",
          version: "1.2.0",
          kind: "systemd",
        },
        installed_deployment_id: null,
        installed_version: null,
        installed: null,
        health: "unknown",
        sync_status: "updating",
        progress_percent: 42,
        attempt_count: 1,
        last_error: null,
        reported_at: null,
        created_at: "2026-10-16T12:00:00Z",
        updated_at: "2026-10-16T12:00:00Z",
      },
    ]);
    renderPanel();
    expect(await screen.findByText("Updating (42%)")).toBeInTheDocument();
  });

  it("shows last_error on failed sync", async () => {
    listMock.mockResolvedValue([
      {
        id: "sw-1",
        organization_id: "org-1",
        device_id: "dev-1",
        workload_key: "camera-agent.service",
        kind: "systemd",
        desired_deployment_id: "dep-1",
        desired_revision: 1,
        desired_spec: {},
        desired: {
          deployment_id: "dep-1",
          deployment_name: null,
          artifact_id: "art-1",
          name: "camera-agent",
          version: "1.2.0",
          kind: "systemd",
        },
        installed_deployment_id: null,
        installed_version: null,
        installed: null,
        health: "unhealthy",
        sync_status: "failed",
        progress_percent: 0,
        attempt_count: 1,
        last_error: "Downloaded artifact failed SHA-256 verification.",
        reported_at: null,
        created_at: "2026-10-16T12:00:00Z",
        updated_at: "2026-10-16T12:00:00Z",
      },
    ]);
    renderPanel();
    expect(await screen.findByText(/SHA-256 verification/i)).toBeInTheDocument();
  });

  it("shows one status: health when in sync, with when it was reported on hover", async () => {
    listMock.mockResolvedValue([inSyncRow()]);
    renderPanel();
    expect(await screen.findByText("Healthy")).toBeInTheDocument();
    expect(screen.queryByText("In sync")).toBeNull();
    expect(screen.getByTitle("Reported just now")).toBeInTheDocument();
  });

  it("marks health stale when the device is offline", async () => {
    listMock.mockResolvedValue([inSyncRow()]);
    renderPanel({ deviceOnline: false });
    expect(await screen.findByText("Stale")).toBeInTheDocument();
    expect(screen.queryByText("Healthy")).not.toBeInTheDocument();
  });

  it("links an unhealthy workload to that app's logs on the Access tab", async () => {
    listMock.mockResolvedValue([
      inSyncRow({
        health: "unhealthy",
        last_error: "container app is not running (exited, exit 1)",
      }),
    ]);
    renderPanel({ canViewLogs: true });

    fireEvent.click(await screen.findByRole("button", { name: "More actions for app" }));
    const link = screen.getByRole("menuitem", { name: "View logs" });
    expect(link).toHaveAttribute(
      "href",
      "/organizations/org-1/devices/dev-1?tab=logs&kind=docker&workload=app#device-logs",
    );
    expect(screen.getByText("Unhealthy")).toBeInTheDocument();
  });

  it("refreshes the installed software list", async () => {
    listMock.mockResolvedValue([inSyncRow()]);
    renderPanel();
    expect(await screen.findByRole("button", { name: "Refresh software" })).toBeInTheDocument();
    expect(listMock).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole("button", { name: "Refresh software" }));
    await waitFor(() => expect(listMock).toHaveBeenCalledTimes(2));
  });

  it("has no logs link when the user cannot view logs", async () => {
    listMock.mockResolvedValue([inSyncRow({ health: "unhealthy", last_error: "down" })]);
    renderPanel();
    expect(await screen.findByText("Unhealthy")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "More actions for app" })).not.toBeInTheDocument();
  });

  it("shows the version and offers an update to a newer one", async () => {
    listMock.mockResolvedValue([inSyncRow({ newer: { artifact_id: "art-2", version: "2.1" } })]);
    renderPanel({ canDeploy: true });
    expect(await screen.findByText("v2.0")).toBeInTheDocument();
    // Every row action is in the "..." menu.
    fireEvent.click(screen.getByRole("button", { name: "More actions for app" }));
    const update = screen.getByRole("menuitem", { name: "Update to 2.1" });
    const href = new URL(update.getAttribute("href")!, "http://x");
    expect(href.pathname).toBe("/organizations/org-1/deployments");
    expect(Object.fromEntries(href.searchParams)).toEqual({
      deploy: "1",
      artifact_id: "art-2",
      device_id: "dev-1",
      from: "dep-1",
    });
  });

  it("offers no update without a newer version or the right to deploy", async () => {
    listMock.mockResolvedValue([inSyncRow({ newer: { artifact_id: "art-2", version: "2.1" } })]);
    renderPanel();
    expect(await screen.findByText("v2.0")).toBeInTheDocument();
    expect(screen.queryByRole("menuitem", { name: /^Update/ })).not.toBeInTheDocument();
  });

  it("shows the version it wants and the one it runs on one line", async () => {
    listMock.mockResolvedValue([
      inSyncRow({
        desired: {
          deployment_id: "dep-2",
          deployment_name: "Kid app v2",
          artifact_id: "art-2",
          name: "app",
          version: "2.1+62fac28a43",
          kind: "docker",
        },
        sync_status: "updating",
        progress_percent: 40,
      }),
    ]);
    renderPanel();
    expect(await screen.findByText("· runs v2.0")).toBeInTheDocument();
    expect(screen.getByTitle("app 2.1+62fac28a43 (device runs 2.0)")).toHaveTextContent(
      "v2.1 · runs v2.0",
    );
    expect(screen.getByText("Updating (40%)")).toBeInTheDocument();
  });

  it("shows the running build when only the build differs", async () => {
    listMock.mockResolvedValue([
      inSyncRow({
        desired: { ...inSyncRow().desired!, deployment_id: "dep-2", version: "2.1+bbb" },
        installed: { ...inSyncRow().installed!, version: "2.1+aaa" },
        installed_version: "2.1+aaa",
        sync_status: "failed",
        health: "unhealthy",
        last_error: "pull failed",
      }),
    ]);
    renderPanel();
    expect(await screen.findByText("· runs 2.1+aaa")).toBeInTheDocument();
    // Failed rollout and an app that is down: both are shown.
    expect(screen.getByText("Failed")).toBeInTheDocument();
    expect(screen.getByText("Unhealthy")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "pull failed" })).toHaveAttribute(
      "href",
      "/organizations/org-1/devices/dev-1/software/sw-1",
    );
  });

  it("drops the build part of a version in the row", async () => {
    listMock.mockResolvedValue([
      inSyncRow({
        desired: { ...inSyncRow().desired!, version: "v2.5.13-1+62fac28a43" },
        installed: { ...inSyncRow().installed!, version: "v2.5.13-1+62fac28a43" },
      }),
    ]);
    renderPanel();
    expect(await screen.findByText("v2.5.13-1")).toBeInTheDocument();
  });

  it("labels an update to a re-pushed version of the same name without repeating it", async () => {
    listMock.mockResolvedValue([inSyncRow({ newer: { artifact_id: "art-2", version: "2.0" } })]);
    renderPanel({ canDeploy: true });
    fireEvent.click(await screen.findByRole("button", { name: "More actions for app" }));
    expect(screen.getByRole("menuitem", { name: "Update to the newer build" })).toBeInTheDocument();
  });

  it("lists the most recently deployed software first", async () => {
    const at = (iso: string, key: string, id: string) =>
      inSyncRow({
        id,
        workload_key: key,
        desired: { ...inSyncRow().desired!, deployment_id: `dep-${id}`, deployed_at: iso },
      });
    listMock.mockResolvedValue([
      at("2026-12-01T10:00:00Z", "alpha", "a"),
      at("2026-12-03T10:00:00Z", "zulu", "z"),
      at("2026-12-02T10:00:00Z", "mike", "m"),
    ]);
    renderPanel();
    await screen.findByText("zulu");
    const names = screen
      .getAllByRole("link")
      .map((link) => link.textContent)
      .filter((text) => ["alpha", "mike", "zulu"].includes(text ?? ""));
    expect(names).toEqual(["zulu", "mike", "alpha"]);
  });

  const groupApp = {
    workload_key: "camera",
    kind: "docker" as const,
    deployment_id: "dep-9",
    name: "camera",
    version: "1.0",
    hub_app: null,
    state: "missing" as const,
    reason: null,
  };
  const inGroup = (...apps: object[]) =>
    vi.mocked(getGroupAppsOfDevice).mockResolvedValue({
      group_id: "g-1",
      group_name: "Plant A",
      apps: apps as never,
    });

  it("shows the apps of the group on a device without any, and installs one on request", async () => {
    listMock.mockResolvedValue([]);
    inGroup(
      groupApp,
      { ...groupApp, workload_key: "gpu-app", reason: "edge-1 is a Pi" },
      { ...groupApp, workload_key: "later", state: "queued" },
    );
    vi.mocked(installDeviceGroupApp).mockResolvedValue({ deployment_ids: ["d"], skipped: [] });
    renderPanel({ canDeploy: true });
    expect(
      await screen.findByText("From group Plant A, not on this device yet"),
    ).toBeInTheDocument();
    expect(screen.getByText("Cannot run here: edge-1 is a Pi")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Install gpu-app" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Install later" })).not.toBeInTheDocument();
    expect(installDeviceGroupApp).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Install camera" }));
    expect(await screen.findByText("Installing camera v1.0.")).toBeInTheDocument();
    expect(installDeviceGroupApp).toHaveBeenCalledWith("t", "org-1", "g-1", "camera", ["dev-1"]);
  });

  it("keeps showing an app of the group while its install starts", async () => {
    listMock.mockResolvedValue([]);
    inGroup({ ...groupApp, state: "installed" });
    renderPanel({ canDeploy: true });
    expect(await screen.findByText("Installing")).toBeInTheDocument();
    expect(screen.queryByText("No apps on this device yet")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Install camera" })).not.toBeInTheDocument();
  });

  it("offers the version of the group on an app that runs another one", async () => {
    listMock.mockResolvedValue([inSyncRow()]);
    inGroup({ ...groupApp, workload_key: "app", version: "3.0", state: "other_version" });
    vi.mocked(installDeviceGroupApp).mockResolvedValue({ deployment_ids: ["d"], skipped: [] });
    renderPanel({ canDeploy: true });
    expect(await screen.findByTitle("The group Plant A should have v3.0")).toBeInTheDocument();
    expect(screen.queryByText(/not on this device yet/)).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "More actions for app" }));
    fireEvent.click(screen.getByRole("menuitem", { name: "Use the group's v3.0" }));
    await waitFor(() => expect(installDeviceGroupApp).toHaveBeenCalled());
  });

  it("does not offer installs to someone who cannot deploy", async () => {
    listMock.mockResolvedValue([]);
    inGroup(groupApp);
    renderPanel();
    expect(await screen.findByText("camera")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Install camera" })).not.toBeInTheDocument();
  });
});
