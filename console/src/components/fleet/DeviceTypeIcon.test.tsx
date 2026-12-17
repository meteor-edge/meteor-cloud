import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import type { DeviceType } from "@/api/fleet";
import { DeviceBoard } from "@/components/fleet/DeviceBoard";
import { DeviceTypeIcon, DeviceTypeLabel } from "@/components/fleet/DeviceTypeIcon";
import { familyLabel, familyLook, groupByFamily } from "@/lib/deviceFamilies";
import { deviceBoard, deviceHas, deviceUnsupported } from "@/lib/deviceSupport";

function type(id: string, family: string | null, extra: Partial<DeviceType> = {}): DeviceType {
  return {
    id,
    organization_id: "org",
    name: id,
    slug: id,
    description: null,
    manufacturer: null,
    model: null,
    architecture: null,
    family,
    badge: null,
    capabilities: {},
    metadata: {},
    device_count: 0,
    artifact_count: 0,
    created_at: "2026-12-17T00:00:00Z",
    updated_at: "2026-12-17T00:00:00Z",
    ...extra,
  };
}

describe("DeviceTypeIcon", () => {
  it("names the family and badge, and shows the badge", () => {
    render(<DeviceTypeIcon family="raspberry-pi" badge="CM4" />);
    expect(screen.getByRole("img", { name: "Raspberry Pi CM4" })).toBeInTheDocument();
    expect(screen.getByTestId("device-type-badge")).toHaveTextContent("CM4");
  });

  it("gives an unknown or missing family the generic look", () => {
    expect(familyLook("toaster")).toBe(familyLook(null));
    expect(familyLabel("toaster")).toBe("toaster");
    // Names of Object's own members are just unknown families.
    expect(familyLook("constructor")).toBe(familyLook(null));
    expect(familyLabel("toString")).toBe("toString");
    render(<DeviceTypeIcon family={null} />);
    expect(screen.getByRole("img", { name: "Other" })).toBeInTheDocument();
    expect(screen.queryByTestId("device-type-badge")).not.toBeInTheDocument();
  });

  it("labels a type in tables, and shows a dash without one", () => {
    const { rerender } = render(
      <DeviceTypeLabel deviceType={{ name: "Jetson Nano", family: "jetson", badge: "Nano" }} />,
    );
    expect(screen.getByText("Jetson Nano")).toBeInTheDocument();
    rerender(<DeviceTypeLabel deviceType={undefined} />);
    expect(screen.getByText("—")).toBeInTheDocument();
  });
});

describe("groupByFamily", () => {
  it("follows the server order, puts unknown families next and Other last", () => {
    const groups = groupByFamily(
      [
        type("a", "other"),
        type("b", "x86"),
        type("c", null),
        type("d", "rockchip"),
        type("e", "raspberry-pi"),
      ],
      ["raspberry-pi", "jetson", "x86", "other"],
    );
    expect(groups.map((group) => [group.family, group.types.map((t) => t.id)])).toEqual([
      ["raspberry-pi", ["e"]],
      ["x86", ["b"]],
      ["rockchip", ["d"]],
      ["other", ["a", "c"]],
    ]);
  });
});

describe("device support", () => {
  it("tells unknown (older agent) from nothing missing", () => {
    expect(deviceUnsupported({ metadata: { capabilities: { docker: true } } })).toBeNull();
    expect(deviceUnsupported({ metadata: { capabilities: { unsupported: {} } } })).toEqual({});
    expect(
      deviceUnsupported({
        metadata: { capabilities: { unsupported: { gpu: "Not yet.", bad: 3 } } },
      }),
    ).toEqual({ gpu: "Not yet." });
    expect(deviceBoard({ metadata: { capabilities: { board: "jetson" } } })).toBe("jetson");
    expect(deviceHas({ metadata: { capabilities: { docker: false } } }, "docker")).toBe(false);
    expect(deviceHas({ metadata: null }, "docker")).toBeNull();
  });
});

describe("DeviceBoard", () => {
  it("shows the type, says an untested board is untested, and lists what is missing", () => {
    render(
      <DeviceBoard
        device={{
          metadata: {
            capabilities: {
              board: "jetson",
              unsupported: {
                gpu: "GPU readings are not supported yet.",
                os_updates: "Stock image.",
              },
            },
          },
        }}
        deviceType={type("NVIDIA Jetson Orin Nano", "jetson", {
          badge: "O-Nano",
          metadata: { support: "untested" },
        })}
      />,
    );
    expect(screen.getByText("NVIDIA Jetson Orin Nano")).toBeInTheDocument();
    expect(screen.getByText(/Not tested on this board yet/)).toBeInTheDocument();
    expect(screen.getByText(/GPU readings: not available on this device/)).toBeInTheDocument();
    // The reported reason for OS updates is shown too.
    expect(screen.getByText(/Full OS updates: not available on this device/)).toBeInTheDocument();
    expect(screen.getByText(/Stock image\./)).toBeInTheDocument();
  });

  it("asks to update an agent that does not report what it supports", () => {
    render(<DeviceBoard device={{ metadata: { capabilities: {} } }} deviceType={undefined} />);
    expect(
      screen.getByText(/Update the agent to see what this device supports/),
    ).toBeInTheDocument();
  });
});
