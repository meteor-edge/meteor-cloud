import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { expect, it, vi } from "vitest";

import * as fleetApi from "@/api/fleet";
import * as hubApi from "@/api/hub";
import { DeviceGroupApps } from "@/components/fleet/DeviceGroupApps";

const app: fleetApi.GroupApp = {
  workload_key: "kidapp",
  kind: "docker",
  deployment_id: "dep-2",
  artifact_id: "art-2",
  name: "team/kidapp",
  version: "2.0+62fac28a43",
  deployed_at: "2026-12-27T10:00:00Z",
  devices: 3,
  other_versions: 1,
  pending: 0,
  problems: 0,
  stopped: 0,
  healthy: 3,
};

function renderApps(deviceCount = 5, canDeploy = true) {
  render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      <MemoryRouter>
        <DeviceGroupApps
          token="t"
          organizationId="org-1"
          groupId="g-1"
          deviceCount={deviceCount}
          canDeploy={canDeploy}
        />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

it("says what to do in a group without apps", async () => {
  vi.spyOn(fleetApi, "listDeviceGroupApps").mockResolvedValue([]);
  renderApps();
  expect(await screen.findByRole("link", { name: "Deploy an app" })).toHaveAttribute(
    "href",
    "/organizations/org-1/deployments?deploy=1",
  );
  cleanup();
  renderApps(5, false);
  expect(await screen.findByText(/No apps on the devices/)).toBeInTheDocument();
  expect(screen.queryByRole("link")).not.toBeInTheDocument();
  cleanup();
  renderApps(0);
  expect(await screen.findByText(/No devices in this group yet/)).toBeInTheDocument();
  expect(screen.queryByRole("link")).not.toBeInTheDocument();
});

it("lists the group's apps with a link to each Deploy", async () => {
  vi.spyOn(fleetApi, "listDeviceGroupApps").mockResolvedValue([
    app,
    {
      ...app,
      workload_key: "hub-node-red",
      deployment_id: "dep-9",
      problems: 2,
      other_versions: 0,
    },
  ]);
  vi.spyOn(hubApi, "listHubApps").mockResolvedValue([
    { slug: "node-red", title: "Node-RED" } as hubApi.HubApp,
  ]);
  renderApps();

  const own = (await screen.findByRole("link", { name: "kidapp" })).closest("tr")!;
  expect(within(own).getByRole("link")).toHaveAttribute(
    "href",
    "/organizations/org-1/deployments/dep-2",
  );
  expect(own).toHaveTextContent("v2.0 (1 on another version)");
  expect(own).toHaveTextContent("3 of 5");
  expect(own).toHaveTextContent("Healthy");

  const hub = (await screen.findByRole("link", { name: "Node-RED" })).closest("tr")!;
  expect(hub).toHaveTextContent("2 with a problem");
});

it.each([
  [{ pending: 1, stopped: 1, healthy: 1 }, "1 installing"],
  [{ stopped: 3, healthy: 0 }, "3 stopped"],
  [{ healthy: 2 }, "Unknown"],
])("does not call an app healthy that is not: %o", async (counts, label) => {
  vi.spyOn(fleetApi, "listDeviceGroupApps").mockResolvedValue([{ ...app, ...counts }]);
  renderApps();
  expect(await screen.findByText(label)).toBeInTheDocument();
});

it("says when the group has no apps", async () => {
  vi.spyOn(fleetApi, "listDeviceGroupApps").mockResolvedValue([]);
  renderApps();
  expect(await screen.findByText(/no apps on the devices of this group/i)).toBeInTheDocument();
});
