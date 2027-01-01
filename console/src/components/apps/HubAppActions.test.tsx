import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import {
  getHubApp,
  getHubInstalled,
  installHubApp,
  previewHubApp,
  rollbackHubApp,
  uninstallHubApp,
  type HubAppDetail,
  type HubInstalledApp,
} from "@/api/hub";
import { HubAppActions } from "@/components/apps/HubAppActions";

vi.mock("@/auth/AuthContext", () => ({ useAuth: () => ({ token: "test-token" }) }));
vi.mock("@/api/organizations", () => ({ getOrganization: vi.fn() }));
vi.mock("@/api/fleet", () => ({
  listDevices: vi.fn(async () => ({ items: [], total: 0, page: 1, page_size: 100 })),
  getDevice: vi.fn(async (_token: string, _org: string, id: string) => ({ id, name: id })),
  listDeviceGroups: vi.fn(async () => []),
  suggestHostname: vi.fn(async () => null),
}));
vi.mock("@/api/hub", () => ({
  getHubApp: vi.fn(),
  getHubInstalled: vi.fn(),
  installHubApp: vi.fn(),
  previewHubApp: vi.fn(),
  rollbackHubApp: vi.fn(),
  uninstallHubApp: vi.fn(),
  updateHubApp: vi.fn(),
}));

const DETAIL: HubAppDetail = {
  slug: "thingsboard-gateway",
  title: "ThingsBoard IoT Gateway",
  summary: "Reads machines",
  categories: ["industrial"],
  version: "3.8.6-1",
  maturity: "stable",
  hidden: false,
  license: { spdx: "Apache-2.0", notes: "" },
  homepage: "https://example.org",
  architectures: ["arm64"],
  requires_apps: ["mosquitto", "meteor-bridge"],
  memory_mb: 64,
  disk_mb: 100,
  sends_data: true,
  web: null,
  icon: "data:,",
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

const onDone = vi.fn();

function renderActions(extra: Partial<HubInstalledApp> = {}) {
  const item: HubInstalledApp = {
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
    ...extra,
  };
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <HubAppActions
          token="test-token"
          organizationId="o1"
          item={item}
          titles={{ mosquitto: "Mosquitto", "meteor-bridge": "MeteorCloud Bridge" }}
          canInstall
          canRollback
          canUninstall
          onDone={onDone}
        />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

function pick(name: string) {
  fireEvent.click(screen.getByRole("button", { name: /^More actions/ }));
  fireEvent.click(screen.getByRole("menuitem", { name }));
}

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(getHubApp).mockResolvedValue(DETAIL);
});

describe("HubAppActions", () => {
  it("rolls back to the version before", async () => {
    vi.mocked(rollbackHubApp).mockResolvedValue({
      app: "thingsboard-gateway",
      device_id: "d1",
      version: "3.8.5-1",
      deployment_id: "dep3",
    });
    renderActions({ version: "3.8.6-1", previous_version: "3.8.5-1", deployment_id: "dep2" });
    pick("Roll back");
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
    await waitFor(() =>
      expect(onDone).toHaveBeenCalledWith("Putting ThingsBoard IoT Gateway 3.8.5-1 back on pi-1."),
    );
  });

  it("says when going back only changes the settings", async () => {
    renderActions({ version: "3.8.6-1", previous_version: "3.8.6-1", deployment_id: "dep2" });
    pick("Roll back");
    const dialog = await screen.findByRole("dialog", { name: "Roll back" });
    expect(dialog).toHaveTextContent("Put the earlier settings of ThingsBoard IoT Gateway back");
    expect(dialog).toHaveTextContent("The version stays 3.8.6-1.");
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
    renderActions();
    pick("Settings");
    expect(await screen.findByLabelText(/Address of the PLC/)).toBeInTheDocument();
    const dialog = screen.getByRole("dialog", { name: /on pi-1/ });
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

  it("moves the keyboard into the settings and back", async () => {
    vi.mocked(getHubApp).mockResolvedValue(DETAIL);
    vi.mocked(getHubInstalled).mockResolvedValue({
      app: "thingsboard-gateway",
      version: "3.8.5-1",
      latest_version: "3.8.6-1",
      device_id: "d1",
      device_name: "pi-1",
      deployment_id: "dep1",
      sync_status: "in_sync",
      values: {},
      passwords_set: [],
      url: null,
    });
    renderActions();
    const more = screen.getByRole("button", { name: /^More actions/ });
    fireEvent.click(more);
    fireEvent.click(screen.getByRole("menuitem", { name: "Settings" }));
    expect(screen.getByRole("dialog")).toHaveFocus();
    expect(await screen.findByLabelText(/Address of the PLC/)).toBeInTheDocument();
    expect(screen.getByRole("dialog")).toHaveFocus();
    fireEvent.keyDown(document.activeElement!, { key: "Escape" });
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(more).toHaveFocus();
  });

  it("uninstalls, optionally with its data, and names what went with it", async () => {
    vi.mocked(uninstallHubApp).mockResolvedValue({
      app: "thingsboard-gateway",
      device_id: "d1",
      removed: ["thingsboard-gateway", "meteor-bridge", "mosquitto"],
    });
    renderActions();
    pick("Uninstall");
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
    await waitFor(() =>
      expect(onDone).toHaveBeenCalledWith(
        expect.stringContaining("and MeteorCloud Bridge and Mosquitto, which nothing else needs."),
      ),
    );
  });

  it("offers no rollback for a first install", () => {
    renderActions();
    fireEvent.click(screen.getByRole("button", { name: /^More actions/ }));
    expect(screen.queryByRole("menuitem", { name: "Roll back" })).not.toBeInTheDocument();
  });
});
