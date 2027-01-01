import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  freeDeviceSpace,
  listDeviceActions,
  listDeviceSoftware,
  type DeviceAction,
  type DeviceSoftware,
} from "@/api/fleet";
import { DeviceStorageCard } from "@/components/fleet/DeviceStorageCard";

vi.mock("@/api/fleet", async () => {
  const actual = await vi.importActual<typeof import("@/api/fleet")>("@/api/fleet");
  return {
    ...actual,
    freeDeviceSpace: vi.fn(),
    listDeviceActions: vi.fn(),
    listDeviceSoftware: vi.fn(),
  };
});

const GB = 1024 ** 3;
const pi = {
  disk_total_bytes: 32 * GB,
  disk_used_bytes: 10 * GB,
  storage_system_logs_bytes: GB,
  storage_images_bytes: 4 * GB,
  storage_build_cache_bytes: 0,
};

function setup(metrics: Record<string, unknown> | null, canFreeSpace = true) {
  render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      <DeviceStorageCard
        token="token"
        organizationId="org-1"
        deviceId="dev-1"
        metrics={metrics}
        canFreeSpace={canFreeSpace}
      />
    </QueryClientProvider>,
  );
}

function cleanup(overrides: Partial<DeviceAction>): DeviceAction {
  return {
    id: "a-1",
    kind: "free_space",
    state: "pending",
    username: null,
    sudo: false,
    last_error: null,
    created_at: "2027-01-01T10:00:00Z",
    sent_at: null,
    reported_at: null,
    ...overrides,
  };
}

const rows = (disk: string) =>
  within(screen.getByRole("region", { name: disk }))
    .getAllByRole("listitem")
    .map((row) => row.textContent);

describe("DeviceStorageCard", () => {
  beforeEach(() => {
    vi.mocked(listDeviceActions).mockResolvedValue({ actions: [] });
    vi.mocked(listDeviceSoftware).mockResolvedValue([]);
  });
  afterEach(() => vi.restoreAllMocks());

  it("lists what uses the disk, biggest first, and the rest", () => {
    setup(pi);
    expect(screen.getByText(/22\.0 GB free of 32\.0 GB/)).toBeInTheDocument();
    expect(rows("Disk")).toEqual([
      "Docker images4.0 GB",
      "System logs1.0 GB",
      "Everything else5.0 GB",
    ]);
  });

  it("shows Docker's own disk apart, and says when it is nearly full", () => {
    setup({ ...pi, docker_disk_total_bytes: 100 * GB, docker_disk_used_bytes: 95 * GB });
    expect(rows("System disk")).toEqual(["System logs1.0 GB", "Everything else9.0 GB"]);
    expect(rows("Docker disk")).toEqual(["Docker images4.0 GB", "Everything else91.0 GB"]);
    expect(screen.getByText(/Nearly full/)).toHaveTextContent("5.0 GB free of 100.0 GB");
  });

  it("shows nothing for an agent that does not measure it", () => {
    setup({ disk_total_bytes: 32 * GB, disk_used_bytes: 10 * GB });
    expect(screen.queryByText("Storage")).not.toBeInTheDocument();
  });

  it("lists the apps that were measured", async () => {
    vi.mocked(listDeviceSoftware).mockResolvedValue([
      { id: "1", workload_key: "small", disk: { images: GB, data: 0, logs: 0 } },
      { id: "2", workload_key: "big", disk: { images: GB, data: 2 * GB, logs: GB } },
      { id: "3", workload_key: "os", disk: null },
    ] as DeviceSoftware[]);
    setup(pi);
    await userEvent.click(await screen.findByText("By app (2)"));
    const [, first] = screen.getAllByRole("row");
    expect(first).toHaveTextContent("big1.0 GB2.0 GB1.0 GB4.0 GB");
  });

  it("asks before it frees space, then waits for the device", async () => {
    const confirm = vi.spyOn(window, "confirm").mockReturnValueOnce(false).mockReturnValue(true);
    vi.mocked(freeDeviceSpace).mockResolvedValue({ actions: [cleanup({})] });
    setup(pi);
    const button = screen.getByRole("button", { name: "Free up space" });
    await userEvent.click(button);
    expect(freeDeviceSpace).not.toHaveBeenCalled();
    await userEvent.click(button);
    expect(await screen.findByText("Waiting for the device.")).toBeInTheDocument();
    expect(button).toBeDisabled();
    expect(confirm.mock.calls[0][0]).toContain("Apps and their data stay");
  });

  it("says how much was freed", async () => {
    vi.mocked(listDeviceActions).mockResolvedValue({
      actions: [cleanup({ state: "done", output: "Freed 2500 MB." })],
    });
    setup(pi);
    expect(await screen.findByText("Freed 2500 MB.")).toBeInTheDocument();
  });

  it("has no button for who may not clean up", () => {
    setup(pi, false);
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
    expect(listDeviceActions).not.toHaveBeenCalled();
  });
});
