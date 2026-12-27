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
    listEndpoints: vi.fn(),
    listDeployedApps: vi.fn(),
  };
});

import { listDeployedApps, listDeviceSoftware, listEndpoints } from "@/api/fleet";

const listMock = vi.mocked(listDeviceSoftware);
const endpointsMock = vi.mocked(listEndpoints);

function renderPanel(
  props: { deviceOnline?: boolean; canViewLogs?: boolean; canDeploy?: boolean } = {},
) {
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
    vi.mocked(listDeployedApps).mockReset();
    vi.mocked(listDeployedApps).mockResolvedValue([]);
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
    expect(await screen.findByText(/no software assigned/i)).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: /deploy software/i })).not.toBeInTheDocument();
  });

  it("shows deploy CTA when canDeploy is set", async () => {
    listMock.mockResolvedValue([]);
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <MemoryRouter>
          <DeviceSoftwarePanel token="t" organizationId="org-1" deviceId="dev-1" canDeploy />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    expect(await screen.findByRole("link", { name: /deploy software/i })).toHaveAttribute(
      "href",
      "/organizations/org-1/deployments?deploy=1&device_id=dev-1",
    );
  });

  it("keeps the deploy button when the device already has software", async () => {
    listMock.mockResolvedValue([inSyncRow()]);
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <MemoryRouter>
          <DeviceSoftwarePanel token="t" organizationId="org-1" deviceId="dev-1" canDeploy />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    expect(await screen.findByRole("link", { name: /deploy software/i })).toHaveAttribute(
      "href",
      "/organizations/org-1/deployments?deploy=1&device_id=dev-1",
    );
  });

  it("hides the deploy button above the table without deploy permission", async () => {
    listMock.mockResolvedValue([inSyncRow()]);
    renderPanel();
    expect(await screen.findByRole("table")).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: /deploy software/i })).not.toBeInTheDocument();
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
    expect(screen.getByText("v1.2.0")).toBeInTheDocument();
    expect(screen.getByText("Pending")).toBeInTheDocument();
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

    const link = await screen.findByRole("link", { name: "View logs" });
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
    expect(screen.queryByRole("link", { name: "View logs" })).not.toBeInTheDocument();
  });

  it("shows the version and offers an update to a newer one", async () => {
    listMock.mockResolvedValue([inSyncRow({ newer: { artifact_id: "art-2", version: "2.1" } })]);
    renderPanel({ canDeploy: true });
    expect(await screen.findByText("v2.0")).toBeInTheDocument();
    const update = screen.getByRole("link", { name: "Update app to 2.1" });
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
    expect(screen.queryByRole("link", { name: /Update app/ })).not.toBeInTheDocument();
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
    const update = await screen.findByRole("link", { name: "Update app to 2.0" });
    expect(update).toHaveTextContent(/^Update$/);
  });

  it("puts an app's Edit on its row, and one Update when a newer artifact exists", async () => {
    vi.mocked(listDeployedApps).mockResolvedValue([
      {
        workload_key: "app",
        spec: { image: "r/app:2.0" },
        repository: "app",
        tag: "2.0",
        tag_moved: true,
        newer_tag: null,
      },
    ] as never);
    listMock.mockResolvedValue([inSyncRow({ newer: { artifact_id: "art-2", version: "2.1" } })]);
    renderPanel({ canDeploy: true });
    expect(await screen.findByRole("button", { name: "Edit app" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Update app to 2.1" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Update 2.0" })).not.toBeInTheDocument();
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
});
