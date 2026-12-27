import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { getMyAccess } from "@/api/access";
import { getDevice, listDeviceGroups, listDevices, suggestHostname } from "@/api/fleet";
import {
  getHubApp,
  getHubInstalled,
  installHubApp,
  listHubApps,
  listHubInstalled,
  listPublishedHubApps,
  previewHubApp,
  publishHubApp,
  rollbackHubApp,
  uninstallHubApp,
  updateHubApp,
  type HubApp,
  type HubAppDetail,
  type HubInstall,
} from "@/api/hub";
import { ApiError } from "@/api/http";
import { getOrganization } from "@/api/organizations";
import { HubAppPage } from "@/pages/hub/HubAppPage";
import { HubPage } from "@/pages/hub/HubPage";

vi.mock("@/auth/AuthContext", () => ({ useAuth: () => ({ token: "test-token" }) }));
vi.mock("@/api/organizations", () => ({ getOrganization: vi.fn() }));
vi.mock("@/api/fleet", () => ({
  listDevices: vi.fn(),
  getDevice: vi.fn(async (_token: string, _org: string, id: string) => ({ id, name: id })),
  listDeviceGroups: vi.fn(),
  suggestHostname: vi.fn(),
}));
vi.mock("@/api/access", () => ({ getMyAccess: vi.fn() }));
vi.mock("@/api/hub", () => ({
  listHubApps: vi.fn(),
  getHubApp: vi.fn(),
  previewHubApp: vi.fn(),
  installHubApp: vi.fn(),
  listHubInstalled: vi.fn(),
  getHubInstalled: vi.fn(),
  updateHubApp: vi.fn(),
  rollbackHubApp: vi.fn(),
  uninstallHubApp: vi.fn(),
  listPublishedHubApps: vi.fn(),
  publishHubApp: vi.fn(),
  setPublishedHubAppListed: vi.fn(),
  removePublishedHubApp: vi.fn(),
}));

function app(slug: string, title: string, extra: Partial<HubApp> = {}): HubApp {
  return {
    slug,
    title,
    summary: `${title} summary text`,
    categories: ["connectivity"],
    version: "1.0.0-1",
    maturity: "beta",
    hidden: false,
    license: { spdx: "Apache-2.0", notes: "" },
    homepage: "https://example.org",
    architectures: ["amd64", "arm64"],
    requires_apps: [],
    memory_mb: 64,
    disk_mb: 100,
    sends_data: false,
    web: null,
    icon: "data:image/svg+xml;base64,PHN2Zy8+",
    ...extra,
  };
}

const APPS = [
  app("mosquitto", "Mosquitto", { hidden: true }),
  app("meteor-bridge", "MeteorCloud Bridge", { hidden: true }),
  app("thingsboard-gateway", "ThingsBoard IoT Gateway", {
    categories: ["connectivity", "industrial"],
    requires_apps: ["mosquitto", "meteor-bridge"],
    sends_data: true,
  }),
  app("node-red", "Node-RED", { categories: ["automation"] }),
  app("my-monitor", "My Monitor", { published: true }),
];

const DETAIL: HubAppDetail = {
  ...APPS[2],
  readme: "Reads **Modbus** machines.",
  license_text: "Apache License",
  variants: [],
  form: [
    {
      name: "modbus_host",
      label: "Address of the PLC",
      help: "",
      type: "string",
      required: true,
      default: null,
      pattern: null,
      min: null,
      max: null,
      max_length: 253,
      options: [],
      columns: [],
      max_rows: 100,
      show_if: {},
    },
  ],
};

function renderAt(path: string, role = "owner") {
  vi.mocked(getOrganization).mockResolvedValue({ name: "Acme", current_user_role: role } as never);
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path="/organizations/:organizationId/hub" element={<HubPage />} />
          <Route path="/organizations/:organizationId/hub/:slug" element={<HubAppPage />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(listHubApps).mockResolvedValue(APPS);
  vi.mocked(getMyAccess).mockResolvedValue({ organizations: [], platform_admin: false });
  vi.mocked(getHubApp).mockResolvedValue(DETAIL);
  vi.mocked(listHubInstalled).mockResolvedValue([
    {
      app: "thingsboard-gateway",
      title: "ThingsBoard IoT Gateway",
      version: "3.8.5-1",
      latest_version: "3.8.6-1",
      device_id: "d1",
      device_name: "pi-1",
      workload_key: "hub-thingsboard-gateway",
      deployment_id: "dep1",
      sync_status: "in_sync",
      health: "healthy",
      ordered_at: "2026-12-24T10:00:00Z",
      device_online: true,
      variant: null,
      url: null,
    },
  ]);
  vi.mocked(listDevices).mockResolvedValue({
    items: [{ id: "d1", name: "pi-1" }],
    total: 1,
    page: 1,
    page_size: 100,
  } as never);
  vi.mocked(listDeviceGroups).mockResolvedValue([]);
  vi.mocked(suggestHostname).mockResolvedValue({
    apps_domain: "example.com",
    name: "thingsboard-gateway",
    hostname: "thingsboard-gateway-k7m2x.example.com",
    available: true,
    device_public_id: "k7m2x",
  });
});

describe("MeteorHub page", () => {
  it("lists the apps users install, filters them, and shows where they run", async () => {
    renderAt("/organizations/o1/hub");
    expect(
      await screen.findByText("ThingsBoard IoT Gateway", { selector: "span" }),
    ).toBeInTheDocument();
    // The broker and the bridge come with other apps.
    expect(screen.queryByText("Mosquitto")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "industrial" }));
    expect(screen.queryByText("Node-RED")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "All" }));
    fireEvent.change(screen.getByLabelText("Search apps"), { target: { value: "node" } });
    expect(screen.getByText("Node-RED")).toBeInTheDocument();
    expect(
      screen.queryByText("ThingsBoard IoT Gateway", { selector: "span" }),
    ).not.toBeInTheDocument();

    const row = (await screen.findByRole("link", { name: "pi-1" })).closest("tr")!;
    expect(within(row).getByText("3.8.6-1 available")).toBeInTheDocument();
    expect(within(row).getByRole("link", { name: "Running" })).toHaveAttribute(
      "href",
      "/organizations/o1/deployments/dep1",
    );
  });
});

describe("MeteorHub installed apps", () => {
  it("shows a failed update and rolls back to the version before", async () => {
    vi.mocked(listHubInstalled).mockResolvedValue([
      {
        app: "thingsboard-gateway",
        title: "ThingsBoard IoT Gateway",
        version: "3.8.6-1",
        latest_version: "3.8.6-1",
        device_id: "d1",
        device_name: "pi-1",
        workload_key: "hub-thingsboard-gateway",
        deployment_id: "dep2",
        sync_status: "rolled_back",
        health: "healthy",
        ordered_at: "2026-12-24T10:00:00Z",
        device_online: true,
        variant: null,
        url: null,
        running_version: "3.8.5-1",
        last_error: "Rolled back to 3.8.5-1: Health check failed",
        previous_version: "3.8.5-1",
      },
    ]);
    vi.mocked(rollbackHubApp).mockResolvedValue({
      app: "thingsboard-gateway",
      device_id: "d1",
      version: "3.8.5-1",
      deployment_id: "dep3",
    });
    renderAt("/organizations/o1/hub");
    const row = (await screen.findByRole("link", { name: "pi-1" })).closest("tr")!;
    expect(within(row).getByText("3.8.6-1 did not start")).toBeInTheDocument();
    expect(within(row).getByText(/Health check failed/)).toBeInTheDocument();
    fireEvent.click(
      within(row).getByRole("button", { name: "Roll back ThingsBoard IoT Gateway on pi-1" }),
    );
    const dialog = await screen.findByRole("dialog", { name: "Roll back" });
    expect(dialog).toHaveTextContent("Put ThingsBoard IoT Gateway 3.8.5-1 back on pi-1?");
    fireEvent.click(within(dialog).getByRole("button", { name: "Roll back" }));
    await waitFor(() =>
      expect(rollbackHubApp).toHaveBeenCalledWith(
        "test-token",
        "o1",
        "d1",
        "thingsboard-gateway",
        "dep2",
      ),
    );
    expect(await screen.findByRole("status")).toHaveTextContent(
      "Putting ThingsBoard IoT Gateway 3.8.5-1 back on pi-1.",
    );
  });

  it("offers no rollback for a first install", async () => {
    renderAt("/organizations/o1/hub");
    await screen.findByRole("button", { name: "Update ThingsBoard IoT Gateway on pi-1" });
    expect(
      screen.queryByRole("button", { name: "Roll back ThingsBoard IoT Gateway on pi-1" }),
    ).not.toBeInTheDocument();
  });

  it("updates an app to the newest version", async () => {
    vi.mocked(updateHubApp).mockResolvedValue({} as never);
    renderAt("/organizations/o1/hub");
    fireEvent.click(
      await screen.findByRole("button", { name: "Update ThingsBoard IoT Gateway on pi-1" }),
    );
    await waitFor(() =>
      expect(updateHubApp).toHaveBeenCalledWith("test-token", "o1", "d1", "thingsboard-gateway"),
    );
    expect(await screen.findByRole("status")).toHaveTextContent(
      "Updating ThingsBoard IoT Gateway on pi-1.",
    );
  });

  it("changes settings, keeping a password left empty", async () => {
    const form = [
      ...DETAIL.form,
      { ...DETAIL.form[0], name: "api_key", label: "API key", type: "password" as const },
    ];
    vi.mocked(getHubApp).mockResolvedValue({ ...DETAIL, form });
    vi.mocked(getHubInstalled).mockResolvedValue({
      app: "thingsboard-gateway",
      version: "3.8.5-1",
      latest_version: "3.8.6-1",
      device_id: "d1",
      device_name: "pi-1",
      deployment_id: "dep1",
      sync_status: "rolled_back",
      values: { modbus_host: "10.0.0.5" },
      passwords_set: ["api_key"],
      url: null,
    });
    vi.mocked(previewHubApp).mockResolvedValue({
      app: "thingsboard-gateway",
      version: "3.8.6-1",
      devices: [
        {
          device_id: "d1",
          device_name: "pi-1",
          can_install: true,
          reason: null,
          variant: null,
          installed_version: "3.8.5-1",
        },
      ],
    });
    vi.mocked(installHubApp).mockResolvedValue({
      app: "thingsboard-gateway",
      device_id: "d1",
      warnings: [],
      steps: [],
    });
    renderAt("/organizations/o1/hub");
    fireEvent.click(
      await screen.findByRole("button", { name: "Settings of ThingsBoard IoT Gateway on pi-1" }),
    );
    const dialog = await screen.findByRole("dialog", { name: /on pi-1/ });
    expect(within(dialog).getByLabelText(/Address of the PLC/)).toHaveValue("10.0.0.5");
    expect(within(dialog).getByRole("alert")).toHaveTextContent(
      "These settings did not start, so pi-1 still runs the app with the earlier ones.",
    );
    expect(within(dialog).getByLabelText(/API key/)).toHaveAttribute(
      "placeholder",
      "Unchanged (type to replace)",
    );
    await waitFor(() =>
      expect(within(dialog).getByRole("button", { name: "Save and install" })).toBeEnabled(),
    );
    fireEvent.click(within(dialog).getByRole("button", { name: "Save and install" }));
    await waitFor(() =>
      expect(installHubApp).toHaveBeenCalledWith(
        "test-token",
        "o1",
        "thingsboard-gateway",
        "d1",
        {
          modbus_host: "10.0.0.5",
        },
        undefined,
      ),
    );
  });

  it("uninstalls, optionally with its data, and names what went with it", async () => {
    vi.mocked(uninstallHubApp).mockResolvedValue({
      app: "thingsboard-gateway",
      device_id: "d1",
      removed: ["thingsboard-gateway", "meteor-bridge", "mosquitto"],
    });
    renderAt("/organizations/o1/hub");
    fireEvent.click(
      await screen.findByRole("button", { name: "Uninstall ThingsBoard IoT Gateway from pi-1" }),
    );
    const dialog = screen.getByRole("dialog", { name: "Uninstall" });
    // The keyboard stays in the dialog.
    const box = within(dialog).getByLabelText("Also delete the data on the device");
    const cancel = within(dialog).getByRole("button", { name: "Cancel" });
    expect(cancel).toHaveFocus();
    fireEvent.keyDown(cancel, { key: "Tab" });
    expect(box).toHaveFocus();
    fireEvent.keyDown(box, { key: "Tab", shiftKey: true });
    expect(cancel).toHaveFocus();
    fireEvent.click(box);
    fireEvent.click(within(dialog).getByRole("button", { name: "Uninstall" }));
    await waitFor(() =>
      expect(uninstallHubApp).toHaveBeenCalledWith(
        "test-token",
        "o1",
        "d1",
        "thingsboard-gateway",
        true,
      ),
    );
    expect(await screen.findByRole("status")).toHaveTextContent(
      "and MeteorCloud Bridge and Mosquitto, which nothing else needs.",
    );
  });

  it("opens an app's web address", async () => {
    vi.mocked(listHubInstalled).mockResolvedValue([
      {
        app: "node-red",
        title: "Node-RED",
        version: "4.1.0-1",
        latest_version: "4.1.0-1",
        device_id: "d1",
        device_name: "pi-1",
        workload_key: "hub-node-red",
        deployment_id: "dep9",
        sync_status: "in_sync",
        health: "healthy",
        ordered_at: "2026-12-24T10:00:00Z",
        device_online: true,
        variant: "standard",
        url: "https://node-red-k7m2x.example.com",
      },
    ]);
    renderAt("/organizations/o1/hub");
    expect(await screen.findByRole("link", { name: "Open Node-RED on pi-1" })).toHaveAttribute(
      "href",
      "https://node-red-k7m2x.example.com",
    );
    expect(screen.getByText("standard build")).toBeInTheDocument();
  });

  it("says when the address has no certificate yet, instead of opening it", async () => {
    vi.mocked(listHubInstalled).mockResolvedValue([
      {
        app: "node-red",
        title: "Node-RED",
        version: "4.1.0-1",
        latest_version: "4.1.0-1",
        device_id: "d1",
        device_name: "pi-1",
        workload_key: "hub-node-red",
        deployment_id: "dep9",
        sync_status: "in_sync",
        health: "healthy",
        ordered_at: "2026-12-24T10:00:00Z",
        device_online: true,
        variant: "standard",
        url: "https://node-red-k7m2x.example.com",
        certificate_status: "pending",
      },
    ]);
    renderAt("/organizations/o1/hub");
    expect(await screen.findByText(/Setting up HTTPS/)).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Open Node-RED on pi-1" })).not.toBeInTheDocument();
  });

  it("lets an operator update but not uninstall", async () => {
    renderAt("/organizations/o1/hub", "operator");
    expect(
      await screen.findByRole("button", { name: "Update ThingsBoard IoT Gateway on pi-1" }),
    ).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^Uninstall/ })).not.toBeInTheDocument();
  });
});

describe("MeteorHub app page", () => {
  it("installs on a device and links each step's deployment", async () => {
    vi.mocked(previewHubApp).mockResolvedValue({
      app: "thingsboard-gateway",
      version: "3.8.6-1",
      devices: [
        {
          device_id: "d1",
          device_name: "pi-1",
          can_install: true,
          reason: null,
          variant: null,
          installed_version: null,
        },
      ],
    });
    vi.mocked(installHubApp).mockResolvedValue({
      app: "thingsboard-gateway",
      device_id: "d1",
      warnings: [],
      steps: [
        {
          app: "mosquitto",
          version: "2.0.21-1",
          status: "installed",
          artifact_id: "a1",
          deployment: null,
        },
        {
          app: "thingsboard-gateway",
          version: "3.8.6-1",
          status: "installing",
          artifact_id: "a3",
          deployment: { id: "dep3", status: "in_progress" },
        },
      ],
    });
    renderAt("/organizations/o1/hub/thingsboard-gateway");
    expect(await screen.findByText("Modbus")).toBeInTheDocument();
    expect(await screen.findByText("Mosquitto, MeteorCloud Bridge")).toBeInTheDocument();
    fireEvent.click(await screen.findByRole("button", { name: "Install" }));

    const dialog = screen.getByRole("dialog");
    fireEvent.click(await within(dialog).findByRole("option", { name: "pi-1" }));
    await waitFor(() =>
      expect(previewHubApp).toHaveBeenCalledWith("test-token", "o1", "thingsboard-gateway", ["d1"]),
    );
    await waitFor(() =>
      expect(within(dialog).getByRole("button", { name: "Install" })).toBeEnabled(),
    );
    fireEvent.click(within(dialog).getByRole("button", { name: "Install" }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent(
      "Address of the PLC: required.",
    );
    expect(installHubApp).not.toHaveBeenCalled();

    fireEvent.change(within(dialog).getByLabelText(/Address of the PLC/), {
      target: { value: "10.0.0.5" },
    });
    fireEvent.click(within(dialog).getByRole("button", { name: "Install" }));
    await waitFor(() =>
      expect(installHubApp).toHaveBeenCalledWith(
        "test-token",
        "o1",
        "thingsboard-gateway",
        "d1",
        {
          modbus_host: "10.0.0.5",
        },
        undefined,
      ),
    );
    expect(await within(dialog).findByText("Already installed or installing")).toBeInTheDocument();
    expect(within(dialog).getByRole("link", { name: "Installing" })).toHaveAttribute(
      "href",
      "/organizations/o1/deployments/dep3",
    );
  });

  it("gives an app with a web page an address, and names the device's build", async () => {
    vi.mocked(getHubApp).mockResolvedValue({
      ...DETAIL,
      form: [],
      variants: ["jetson", "standard"],
      web: {
        service: "gateway",
        port: 8088,
        label: "Open the gateway",
        login: "app",
        default_off: false,
      },
    });
    vi.mocked(previewHubApp).mockResolvedValue({
      app: "thingsboard-gateway",
      version: "3.8.6-1",
      devices: [
        {
          device_id: "d1",
          device_name: "pi-1",
          can_install: true,
          reason: null,
          variant: "jetson",
          installed_version: null,
        },
      ],
    });
    vi.mocked(installHubApp).mockResolvedValue({
      app: "thingsboard-gateway",
      device_id: "d1",
      warnings: [],
      steps: [],
    });
    renderAt("/organizations/o1/hub/thingsboard-gateway");
    expect(await screen.findByText(/One per device type \(jetson, standard\)/)).toBeInTheDocument();
    fireEvent.click(await screen.findByRole("button", { name: "Install" }));
    const dialog = screen.getByRole("dialog");
    fireEvent.click(await within(dialog).findByRole("option", { name: "pi-1" }));
    expect(await within(dialog).findByText(/gets the/)).toHaveTextContent(
      "pi-1 gets the jetson build.",
    );
    expect(within(dialog).getByLabelText("Give it a web address")).toBeChecked();
    const address = within(dialog).getByLabelText("Address");
    await waitFor(() => expect(address).toHaveValue("thingsboard-gateway"));
    expect(within(dialog).getByText("-k7m2x.example.com")).toBeInTheDocument();
    expect(within(dialog).getByText(/forwards to port 8088 on the device/)).toBeInTheDocument();
    fireEvent.change(address, { target: { value: "plant" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Install" }));
    await waitFor(() =>
      expect(installHubApp).toHaveBeenCalledWith(
        "test-token",
        "o1",
        "thingsboard-gateway",
        "d1",
        {},
        {
          enabled: true,
          name: "plant",
        },
      ),
    );
  });

  it("leaves an address nobody touched to the server", async () => {
    vi.mocked(getHubApp).mockResolvedValue({
      ...DETAIL,
      form: [],
      variants: ["jetson", "standard"],
      web: {
        service: "gateway",
        port: 8088,
        label: "Open the gateway",
        login: "app",
        default_off: false,
      },
    });
    vi.mocked(previewHubApp).mockResolvedValue({
      app: "thingsboard-gateway",
      version: "3.8.6-1",
      devices: [
        {
          device_id: "d1",
          device_name: "pi-1",
          can_install: true,
          reason: null,
          variant: "jetson",
          installed_version: null,
          web_address_off: true,
        },
      ],
    });
    vi.mocked(installHubApp).mockResolvedValue({
      app: "thingsboard-gateway",
      device_id: "d1",
      warnings: [],
      steps: [],
    });
    renderAt("/organizations/o1/hub/thingsboard-gateway");
    fireEvent.click(await screen.findByRole("button", { name: "Install" }));
    const dialog = screen.getByRole("dialog");
    fireEvent.click(await within(dialog).findByRole("option", { name: "pi-1" }));
    expect(await within(dialog).findByText(/gets the/)).toHaveTextContent(
      "pi-1 gets the jetson build.",
    );
    expect(within(dialog).getByLabelText("Give it a web address")).toBeChecked();
    expect(within(dialog).getByText(/No address now on pi-1/)).toBeInTheDocument();
    expect(within(dialog).getByLabelText("Address")).toHaveValue("");
    fireEvent.click(within(dialog).getByRole("button", { name: "Install" }));
    await waitFor(() =>
      expect(installHubApp).toHaveBeenCalledWith(
        "test-token",
        "o1",
        "thingsboard-gateway",
        "d1",
        {},
        undefined,
      ),
    );
    fireEvent.click(within(dialog).getByRole("button", { name: "Done" }));
    fireEvent.click(await screen.findByRole("button", { name: "Install" }));
    const again = screen.getByRole("dialog");
    fireEvent.click(await within(again).findByRole("option", { name: "pi-1" }));
    fireEvent.click(await within(again).findByRole("button", { name: "Turn it on" }));
    fireEvent.click(within(again).getByRole("button", { name: "Install" }));
    await waitFor(() =>
      expect(vi.mocked(installHubApp).mock.lastCall?.[5]).toEqual({ enabled: true }),
    );
  });

  it("installs on every device of a group, leaving out those that cannot run it", async () => {
    vi.mocked(getHubApp).mockResolvedValue({ ...DETAIL, form: [] });
    vi.mocked(listDeviceGroups).mockResolvedValue([
      { id: "g1", name: "Boilers", device_count: 3 } as never,
    ]);
    vi.mocked(listDevices).mockImplementation(
      async (_token, _org, params) =>
        (params?.device_group_id
          ? {
              items: [
                { id: "d1", name: "pi-1" },
                { id: "d2", name: "pi-2" },
                { id: "d3", name: "pi-3" },
              ],
              total: 3,
              page: 1,
              page_size: 100,
            }
          : { items: [{ id: "d1", name: "pi-1" }], total: 1, page: 1, page_size: 100 }) as never,
    );
    const fit = (id: string, can_install: boolean) => ({
      device_id: id,
      device_name: id.replace("d", "pi-"),
      can_install,
      reason: can_install ? null : `The agent on ${id.replace("d", "pi-")} is too old.`,
      variant: null,
      installed_version: null,
    });
    vi.mocked(previewHubApp).mockResolvedValue({
      app: "thingsboard-gateway",
      version: "3.8.6-1",
      devices: [fit("d1", true), fit("d2", true), fit("d3", false)],
    });
    vi.mocked(installHubApp).mockImplementation(async (_t, _o, _s, deviceId) => {
      if (deviceId === "d2") throw new ApiError(422, "x", "pi-2 is offline.");
      return { app: "thingsboard-gateway", device_id: deviceId, warnings: [], steps: [] };
    });
    renderAt("/organizations/o1/hub/thingsboard-gateway");
    fireEvent.click(await screen.findByRole("button", { name: "Install" }));
    const dialog = screen.getByRole("dialog");
    fireEvent.change(await within(dialog).findByLabelText("Add a group"), {
      target: { value: "g1" },
    });
    expect(await within(dialog).findByText(/3 chosen/)).toBeInTheDocument();
    // The group's names are known: no request per device.
    expect(within(dialog).getByRole("button", { name: "Remove pi-3" })).toBeInTheDocument();
    expect(getDevice).not.toHaveBeenCalled();
    expect(await within(dialog).findByText("The agent on pi-3 is too old.")).toBeInTheDocument();
    const install = await within(dialog).findByRole("button", { name: "Install on 2 devices" });
    await waitFor(() => expect(install).toBeEnabled());
    fireEvent.click(install);
    expect(await within(dialog).findByText(/1 of 2 devices accepted/)).toBeInTheDocument();
    expect(within(dialog).getByText("pi-2 is offline.")).toBeInTheDocument();
    expect(installHubApp).toHaveBeenCalledTimes(2);
    expect(vi.mocked(installHubApp).mock.calls.map((call) => call[3])).toEqual(["d1", "d2"]);

    // Again for the one that refused, from the same form.
    vi.mocked(previewHubApp).mockResolvedValue({
      app: "thingsboard-gateway",
      version: "3.8.6-1",
      devices: [fit("d2", true)],
    });
    fireEvent.click(within(dialog).getByRole("button", { name: "Try the other one again" }));
    const again = await within(dialog).findByRole("button", { name: "Install" });
    await waitFor(() => expect(again).toBeEnabled());
    fireEvent.click(again);
    expect(await within(dialog).findByText("pi-2 is offline.")).toBeInTheDocument();
    expect(vi.mocked(installHubApp).mock.calls.map((call) => call[3])).toEqual(["d1", "d2", "d2"]);
  });

  it("asks again when a group changed while it loaded", async () => {
    vi.mocked(getHubApp).mockResolvedValue({ ...DETAIL, form: [] });
    vi.mocked(listDeviceGroups).mockResolvedValue([
      { id: "g1", name: "Boilers", device_count: 2 } as never,
    ]);
    // Two devices, but one was renamed between the pages and is missing.
    vi.mocked(listDevices).mockResolvedValue({
      items: [{ id: "d1", name: "pi-1" }],
      total: 2,
      page: 1,
      page_size: 100,
    } as never);
    renderAt("/organizations/o1/hub/thingsboard-gateway");
    fireEvent.click(await screen.findByRole("button", { name: "Install" }));
    const dialog = screen.getByRole("dialog");
    fireEvent.change(await within(dialog).findByLabelText("Add a group"), {
      target: { value: "g1" },
    });
    expect(await within(dialog).findByText(/The group changed/)).toBeInTheDocument();
    expect(within(dialog).queryByText(/chosen/)).not.toBeInTheDocument();
  });

  it("stops an install on several devices when it is closed", async () => {
    vi.mocked(getHubApp).mockResolvedValue({
      ...DETAIL,
      form: [],
      web: {
        service: "gateway",
        port: 8088,
        label: "Open the gateway",
        login: "app",
        default_off: false,
      },
    });
    const devices = ["d1", "d2"].map((id) => ({ id, name: id.replace("d", "pi-") }));
    vi.mocked(listDevices).mockResolvedValue({
      items: devices,
      total: 2,
      page: 1,
      page_size: 100,
    } as never);
    vi.mocked(previewHubApp).mockResolvedValue({
      app: "thingsboard-gateway",
      version: "3.8.6-1",
      devices: devices.map(({ id, name }) => ({
        device_id: id,
        device_name: name,
        can_install: true,
        reason: null,
        variant: null,
        installed_version: id === "d1" ? "3.8.6-1" : null,
      })),
    });
    let answer: (install: HubInstall) => void = () => {};
    vi.mocked(installHubApp).mockReturnValue(
      new Promise((resolve) => {
        answer = resolve;
      }),
    );
    renderAt("/organizations/o1/hub/thingsboard-gateway");
    fireEvent.click(await screen.findByRole("button", { name: "Install" }));
    const dialog = screen.getByRole("dialog");
    fireEvent.click(await within(dialog).findByRole("option", { name: "pi-1" }));
    fireEvent.click(within(dialog).getByRole("option", { name: "pi-2" }));
    const install = await within(dialog).findByRole("button", { name: "Install on 2 devices" });
    await waitFor(() => expect(install).toBeEnabled());
    // One device has the app: untouched, the address field does not promise a new one.
    expect(within(dialog).getByLabelText("Address")).toHaveValue("");
    expect(within(dialog).getByText(/a device keeps the address it has/)).toBeInTheDocument();
    fireEvent.click(install);
    await waitFor(() => expect(installHubApp).toHaveBeenCalledTimes(1));
    fireEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
    await act(async () =>
      answer({ app: "thingsboard-gateway", device_id: "d1", warnings: [], steps: [] }),
    );
    expect(installHubApp).toHaveBeenCalledTimes(1);
  });

  it("does not call a lost answer a refusal", async () => {
    vi.mocked(getHubApp).mockResolvedValue({ ...DETAIL, form: [] });
    const devices = ["d1", "d2"].map((id) => ({ id, name: id.replace("d", "pi-") }));
    vi.mocked(listDevices).mockResolvedValue({
      items: devices,
      total: 2,
      page: 1,
      page_size: 100,
    } as never);
    vi.mocked(previewHubApp).mockResolvedValue({
      app: "thingsboard-gateway",
      version: "3.8.6-1",
      devices: devices.map(({ id, name }) => ({
        device_id: id,
        device_name: name,
        can_install: true,
        reason: null,
        variant: null,
        installed_version: null,
      })),
    });
    vi.mocked(installHubApp)
      .mockResolvedValueOnce({
        app: "thingsboard-gateway",
        device_id: "d1",
        warnings: [],
        steps: [],
      })
      .mockRejectedValueOnce(new TypeError("network"));
    renderAt("/organizations/o1/hub/thingsboard-gateway");
    fireEvent.click(await screen.findByRole("button", { name: "Install" }));
    const dialog = screen.getByRole("dialog");
    fireEvent.click(await within(dialog).findByRole("option", { name: "pi-1" }));
    fireEvent.click(within(dialog).getByRole("option", { name: "pi-2" }));
    const install = await within(dialog).findByRole("button", { name: "Install on 2 devices" });
    await waitFor(() => expect(install).toBeEnabled());
    fireEvent.click(install);
    expect(await within(dialog).findByText(/No answer from the server/)).toBeInTheDocument();
    expect(within(dialog).queryByText(/refused/)).not.toBeInTheDocument();
  });

  it("says why a device cannot run the app", async () => {
    vi.mocked(previewHubApp).mockResolvedValue({
      app: "thingsboard-gateway",
      version: "3.8.6-1",
      devices: [
        {
          device_id: "d1",
          device_name: "pi-1",
          can_install: false,
          reason: "The agent on pi-1 is too old for these settings.",
          variant: null,
          installed_version: null,
        },
      ],
    });
    renderAt("/organizations/o1/hub/thingsboard-gateway");
    fireEvent.click(await screen.findByRole("button", { name: "Install" }));
    const dialog = screen.getByRole("dialog");
    fireEvent.click(await within(dialog).findByRole("option", { name: "pi-1" }));
    expect(await within(dialog).findByText(/too old/)).toBeInTheDocument();
    expect(within(dialog).getByRole("button", { name: "Install" })).toBeDisabled();
  });

  it("finds devices by name in a large fleet", async () => {
    vi.mocked(listDevices).mockResolvedValue({
      items: [{ id: "d1", name: "pi-1" }],
      total: 150,
      page: 1,
      page_size: 100,
    } as never);
    renderAt("/organizations/o1/hub/thingsboard-gateway");
    fireEvent.click(await screen.findByRole("button", { name: "Install" }));
    const dialog = screen.getByRole("dialog");
    fireEvent.change(await within(dialog).findByRole("searchbox", { name: "Find a device" }), {
      target: { value: "boiler" },
    });
    await waitFor(() =>
      expect(listDevices).toHaveBeenLastCalledWith(
        "test-token",
        "o1",
        expect.objectContaining({ search: "boiler" }),
      ),
    );
  });

  it("offers another try when the devices cannot be loaded", async () => {
    vi.mocked(listDevices).mockRejectedValueOnce(new Error("offline"));
    renderAt("/organizations/o1/hub/thingsboard-gateway");
    fireEvent.click(await screen.findByRole("button", { name: "Install" }));
    const dialog = screen.getByRole("dialog");
    fireEvent.click(await within(dialog).findByRole("button", { name: "Try again" }));
    expect(await within(dialog).findByRole("option", { name: "pi-1" })).toBeInTheDocument();
  });

  it("has no Install for a viewer", async () => {
    renderAt("/organizations/o1/hub/thingsboard-gateway", "viewer");
    expect(await screen.findByText("Modbus")).toBeInTheDocument();
    await waitFor(() => expect(getOrganization).toHaveBeenCalled());
    expect(screen.queryByRole("button", { name: "Install" })).not.toBeInTheDocument();
  });
});

describe("apps published by platform admins", () => {
  it("marks published apps and shows the upload only to platform admins", async () => {
    renderAt("/organizations/org-1/hub");
    const card = await screen.findByText("My Monitor");
    expect(within(card.closest("a")!).getByText("Published here")).toBeTruthy();
    await waitFor(() => expect(getMyAccess).toHaveBeenCalled());
    expect(screen.queryByRole("button", { name: "Create app" })).toBeNull();
  });

  it("lets a platform admin upload an app archive", async () => {
    vi.mocked(getMyAccess).mockResolvedValue({ organizations: [], platform_admin: true });
    vi.mocked(listPublishedHubApps).mockResolvedValue([
      {
        slug: "my-monitor",
        title: "My Monitor",
        version: "1.0-1",
        listed: true,
        builtin: false,
        size_bytes: 10,
        checksum_sha256: "0".repeat(64),
        installed_on: 2,
        updated_at: "2026-12-23T00:00:00Z",
      },
    ]);
    vi.mocked(publishHubApp).mockRejectedValue(new Error("my-app: image needs a sha256 digest"));
    renderAt("/organizations/org-1/hub");
    expect(await screen.findByText("on 2 device(s)")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Remove" })).toHaveProperty("disabled", true);
    const file = new File(["x"], "my-app.tar.gz", { type: "application/gzip" });
    fireEvent.change(screen.getByLabelText("App archive"), { target: { files: [file] } });
    await waitFor(() => expect(publishHubApp).toHaveBeenCalledWith("test-token", file));
    expect((await screen.findByRole("alert")).textContent).toContain("sha256 digest");
  });

  it("opens the editor of the app that was searched for", async () => {
    vi.mocked(getMyAccess).mockResolvedValue({ organizations: [], platform_admin: true });
    vi.mocked(listPublishedHubApps).mockResolvedValue([]);
    renderAt("/organizations/org-1/hub");
    const search = await screen.findByLabelText("New version of an app");
    await screen.findByText("Nothing published yet.");
    fireEvent.change(search, { target: { value: "My Mon" } });
    expect(search).toBeInTheDocument();
    const option = document.querySelector<HTMLOptionElement>(
      '#edit-app-names [value^="My Monitor "]',
    )!;
    fireEvent.change(search, { target: { value: option.value } });
    await waitFor(() => expect(search).not.toBeInTheDocument());
  });

  it("says when the published apps cannot be loaded", async () => {
    vi.mocked(getMyAccess).mockResolvedValue({ organizations: [], platform_admin: true });
    vi.mocked(listPublishedHubApps).mockRejectedValueOnce(new Error("offline"));
    renderAt("/organizations/org-1/hub");
    expect((await screen.findByRole("alert")).textContent).toContain("offline");
    vi.mocked(listPublishedHubApps).mockResolvedValue([]);
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByText("Nothing published yet.")).toBeTruthy();
  });
});
