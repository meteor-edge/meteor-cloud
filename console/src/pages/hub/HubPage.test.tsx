import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { getMyAccess } from "@/api/access";
import { listDevices } from "@/api/fleet";
import {
  getHubApp,
  getHubInstalled,
  installHubApp,
  listHubApps,
  listHubInstalled,
  listPublishedHubApps,
  previewHubApp,
  publishHubApp,
  uninstallHubApp,
  updateHubApp,
  type HubApp,
  type HubAppDetail,
} from "@/api/hub";
import { getOrganization } from "@/api/organizations";
import { HubAppPage } from "@/pages/hub/HubAppPage";
import { HubPage } from "@/pages/hub/HubPage";

vi.mock("@/auth/AuthContext", () => ({ useAuth: () => ({ token: "test-token" }) }));
vi.mock("@/api/organizations", () => ({ getOrganization: vi.fn() }));
vi.mock("@/api/fleet", () => ({ listDevices: vi.fn() }));
vi.mock("@/api/access", () => ({ getMyAccess: vi.fn() }));
vi.mock("@/api/hub", () => ({
  listHubApps: vi.fn(),
  getHubApp: vi.fn(),
  previewHubApp: vi.fn(),
  installHubApp: vi.fn(),
  listHubInstalled: vi.fn(),
  getHubInstalled: vi.fn(),
  updateHubApp: vi.fn(),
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
      sync_status: "in_sync",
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
    expect(within(dialog).getByLabelText(/API key/)).toHaveAttribute(
      "placeholder",
      "Unchanged (type to replace)",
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
    fireEvent.click(within(dialog).getByLabelText("Also delete its data on the device"));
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
    await within(dialog).findByRole("option", { name: "pi-1" });
    fireEvent.change(within(dialog).getByLabelText("Device"), { target: { value: "d1" } });
    await waitFor(() =>
      expect(previewHubApp).toHaveBeenCalledWith("test-token", "o1", "thingsboard-gateway", ["d1"]),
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
    expect(await within(dialog).findByText("Already on the device")).toBeInTheDocument();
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
    await within(dialog).findByRole("option", { name: "pi-1" });
    fireEvent.change(within(dialog).getByLabelText("Device"), { target: { value: "d1" } });
    expect(await within(dialog).findByText(/gets the/)).toHaveTextContent(
      "pi-1 gets the jetson build.",
    );
    expect(within(dialog).getByLabelText("Give it a web address")).toBeChecked();
    fireEvent.change(within(dialog).getByLabelText("Address (optional)"), {
      target: { value: "plant-k7m2x.example.com" },
    });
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
          hostname: "plant-k7m2x.example.com",
        },
      ),
    );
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
    await within(dialog).findByRole("option", { name: "pi-1" });
    fireEvent.change(within(dialog).getByLabelText("Device"), { target: { value: "d1" } });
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
    fireEvent.change(await within(dialog).findByLabelText("Find a device"), {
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
    expect(screen.queryByRole("button", { name: "Publish app" })).toBeNull();
  });

  it("lets a platform admin upload an app archive", async () => {
    vi.mocked(getMyAccess).mockResolvedValue({ organizations: [], platform_admin: true });
    vi.mocked(listPublishedHubApps).mockResolvedValue([
      {
        slug: "my-monitor",
        title: "My Monitor",
        version: "1.0-1",
        listed: true,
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
});
