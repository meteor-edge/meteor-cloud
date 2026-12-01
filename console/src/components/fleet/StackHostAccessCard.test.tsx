import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { updateDeviceType, type DeviceType } from "@/api/fleet";
import { StackHostAccessCard, stackHostAccess } from "@/components/fleet/StackHostAccessCard";

vi.mock("@/api/fleet", async () => {
  const actual = await vi.importActual<typeof import("@/api/fleet")>("@/api/fleet");
  return { ...actual, updateDeviceType: vi.fn() };
});

const PI = {
  id: "dt-1",
  name: "Pi 5",
  capabilities: { gpio: true, stack: { devices: ["/dev/video0"], host_network: true } },
} as unknown as DeviceType;

describe("StackHostAccessCard", () => {
  it("reads missing settings as nothing allowed", () => {
    expect(stackHostAccess({ capabilities: {} })).toEqual({
      devices: [],
      host_paths: [],
      host_network: false,
      privileged: false,
    });
  });

  it("saves the lists and keeps other capabilities", async () => {
    vi.mocked(updateDeviceType).mockResolvedValue(PI);
    const onSaved = vi.fn().mockResolvedValue(undefined);
    const user = userEvent.setup();
    render(
      <StackHostAccessCard
        deviceType={PI}
        canManage
        token="t"
        organizationId="org-1"
        onSaved={onSaved}
      />,
    );
    expect(screen.getByLabelText("Devices")).toHaveValue("/dev/video0");
    await user.type(screen.getByLabelText("Host paths"), "/opt/models,  /data ");
    await user.click(screen.getByLabelText(/privileged containers/));
    await user.click(screen.getByRole("button", { name: "Save stack settings" }));
    expect(updateDeviceType).toHaveBeenCalledWith("t", "org-1", "dt-1", {
      capabilities: {
        gpio: true,
        stack: {
          devices: ["/dev/video0"],
          host_paths: ["/opt/models", "/data"],
          host_network: true,
          privileged: true,
        },
      },
    });
    expect(onSaved).toHaveBeenCalled();
  });

  it("shows read-only settings to members who cannot change them", () => {
    render(
      <StackHostAccessCard
        deviceType={PI}
        canManage={false}
        token="t"
        organizationId="org-1"
        onSaved={vi.fn()}
      />,
    );
    expect(screen.getByText("Devices: /dev/video0")).toBeInTheDocument();
    expect(screen.getByText("Device network allowed")).toBeInTheDocument();
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });
});
