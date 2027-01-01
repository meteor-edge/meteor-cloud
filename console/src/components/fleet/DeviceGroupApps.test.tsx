import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { expect, it, vi } from "vitest";

import * as fleetApi from "@/api/fleet";
import * as hubApi from "@/api/hub";
import { ApiError } from "@/api/http";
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
  saved: true,
  missing: 0,
  hub_app: null,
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
          canInstallHub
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
  expect(own).toHaveTextContent("v2.0 (1 on another)");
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

it("installs a missing app on the devices it shows", async () => {
  vi.spyOn(fleetApi, "listDeviceGroupApps").mockResolvedValue([{ ...app, missing: 3 }]);
  vi.spyOn(fleetApi, "listDevicesWithoutApp").mockResolvedValue([
    { device_id: "d-1", device_name: "edge-1", reason: null },
    { device_id: "d-2", device_name: "edge-2", reason: null },
    { device_id: "d-3", device_name: "edge-3", reason: "edge-3 is a Jetson" },
  ]);
  const install = vi
    .spyOn(fleetApi, "installDeviceGroupApp")
    .mockResolvedValue({ deployment_ids: ["dep-5"], skipped: [] });
  renderApps();
  fireEvent.click(await screen.findByRole("button", { name: "Install kidapp on 3 missing" }));
  const dialog = await screen.findByRole("dialog", { name: "Install kidapp v2.0" });
  expect(await within(dialog).findByText("edge-1")).toBeInTheDocument();
  expect(within(dialog).getByText("edge-3: edge-3 is a Jetson")).toBeInTheDocument();
  expect(install).not.toHaveBeenCalled();
  fireEvent.click(within(dialog).getByRole("button", { name: "Install on 2 devices" }));
  expect(await screen.findByText("Installing kidapp on 2 devices.")).toBeInTheDocument();
  expect(install).toHaveBeenCalledWith("t", "org-1", "g-1", "kidapp", ["d-1", "d-2"]);
});

it("shows who misses the app now when the group changed under the dialog", async () => {
  vi.spyOn(fleetApi, "listDeviceGroupApps").mockResolvedValue([{ ...app, missing: 2 }]);
  const edge1 = { device_id: "d-1", device_name: "edge-1", reason: null };
  vi.spyOn(fleetApi, "listDevicesWithoutApp")
    .mockResolvedValueOnce([edge1, { device_id: "d-2", device_name: "edge-2", reason: null }])
    .mockResolvedValue([edge1]);
  vi.spyOn(fleetApi, "installDeviceGroupApp").mockRejectedValue(
    new ApiError(409, "group_devices_changed", "Some of these devices are no longer in the group."),
  );
  renderApps();
  fireEvent.click(await screen.findByRole("button", { name: "Install kidapp on 2 missing" }));
  fireEvent.click(await screen.findByRole("button", { name: "Install on 2 devices" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("no longer in the group");
  expect(await screen.findByRole("button", { name: "Install on 1 device" })).toBeEnabled();
});

it("keeps the group's list and the other apps apart, and moves an app between them", async () => {
  vi.spyOn(fleetApi, "listDeviceGroupApps").mockResolvedValue([
    { ...app, devices: 0, healthy: 0 },
    { ...app, workload_key: "sensor", deployment_id: "dep-7", saved: false },
  ]);
  const add = vi.spyOn(fleetApi, "addDeviceGroupApp").mockResolvedValue([]);
  const remove = vi.spyOn(fleetApi, "removeDeviceGroupApp").mockResolvedValue();
  renderApps();
  expect(await screen.findByText("On some devices, not on the group's list")).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "kidapp" }).closest("tr")).toHaveTextContent(
    "Not installed",
  );
  fireEvent.click(screen.getByRole("button", { name: "More actions for sensor" }));
  fireEvent.click(screen.getByRole("menuitem", { name: "Add to the group's list" }));
  expect(await screen.findByText("sensor is on the group's list now.")).toBeInTheDocument();
  expect(add).toHaveBeenCalledWith("t", "org-1", "g-1", "dep-7");
  fireEvent.click(screen.getByRole("button", { name: "More actions for kidapp" }));
  fireEvent.click(screen.getByRole("menuitem", { name: "Remove from the group's list" }));
  expect(await screen.findByText(/kidapp is off the group's list/)).toBeInTheDocument();
  expect(remove).toHaveBeenCalledWith("t", "org-1", "g-1", "kidapp");
});

it("only shows the list to someone who cannot deploy", async () => {
  vi.spyOn(fleetApi, "listDeviceGroupApps").mockResolvedValue([{ ...app, missing: 2 }]);
  renderApps(5, false);
  await screen.findByRole("link", { name: "kidapp" });
  expect(screen.queryByRole("button", { name: /kidapp/ })).not.toBeInTheDocument();
});
