import { describe, expect, it } from "vitest";

import {
  deviceOsEngine,
  osPhaseLabel,
  osUpdateSupport,
  skipsOsUpdate,
  versionTuple,
} from "@/lib/osUpdate";

describe("osPhaseLabel", () => {
  it("describes each phase", () => {
    expect(osPhaseLabel("rebooting")).toBe("rebooting into the new OS");
    expect(osPhaseLabel("rolling_back")).toBe("going back to the previous OS");
  });

  it("is null when no update runs and readable for a phase it does not know", () => {
    expect(osPhaseLabel(null)).toBeNull();
    expect(osPhaseLabel(undefined)).toBeNull();
    expect(osPhaseLabel("waiting_for_power")).toBe("waiting for power");
  });
});

describe("skipsOsUpdate", () => {
  const ab = (engine: string) => ({ metadata: { capabilities: { os: { engine } } } });

  it("keeps devices running the release's engine", () => {
    expect(skipsOsUpdate(ab("mender"), { engine: "mender" })).toBe(false);
    expect(skipsOsUpdate(ab("mender"), {})).toBe(false);
    expect(skipsOsUpdate(ab("kairos"), { engine: "kairos" })).toBe(false);
  });

  it("skips stock devices, silent devices and other engines", () => {
    expect(
      skipsOsUpdate({ metadata: { capabilities: { docker: true } } }, { engine: "mender" }),
    ).toBe(true);
    expect(skipsOsUpdate({ metadata: null }, { engine: "mender" })).toBe(true);
    expect(skipsOsUpdate(ab("kairos"), { engine: "mender" })).toBe(true);
    expect(deviceOsEngine(ab("mender"))).toBe("mender");
  });
});

describe("skipsOsUpdate mirrors the server's other checks", () => {
  const pi4 = (extra: Record<string, unknown> = {}, agent: string | null = "0.6.0") => ({
    agent_version: agent,
    metadata: {
      capabilities: { os: { engine: "mender", device_type: "raspberrypi4_64", ...extra } },
    },
  });

  it("skips a board the release is not for", () => {
    expect(skipsOsUpdate(pi4(), { compatible_device_types: ["raspberrypi5_64"] })).toBe(true);
    expect(skipsOsUpdate(pi4(), { compatible_device_types: ["raspberrypi4_64"] })).toBe(false);
    expect(skipsOsUpdate(pi4(), { compatible_device_types: [] })).toBe(false);
  });

  it("skips an agent that is too old or does not say its version", () => {
    expect(skipsOsUpdate(pi4({}, "0.5.9"), { min_agent_version: "0.6.0" })).toBe(true);
    expect(skipsOsUpdate(pi4({}, null), { min_agent_version: "0.6.0" })).toBe(true);
    expect(skipsOsUpdate(pi4({}, "v0.6.1-dev"), { min_agent_version: "0.6.0" })).toBe(false);
    expect(skipsOsUpdate(pi4({}, "0.10.0"), { min_agent_version: "0.9.3" })).toBe(false);
  });

  it("skips a device in the middle of another OS update", () => {
    expect(skipsOsUpdate(pi4({ phase: "verifying" }), {})).toBe(true);
    expect(skipsOsUpdate(pi4({ phase: "downloading" }), {})).toBe(false);
  });

  it("reads versions like the server", () => {
    expect(versionTuple("v1.2.3-rc1")).toEqual([1, 2, 3]);
    expect(versionTuple("latest")).toBeNull();
  });
});

describe("osUpdateSupport", () => {
  it("describes an A/B device", () => {
    const device = {
      metadata: {
        capabilities: {
          os_updates: true,
          os: {
            engine: "mender",
            device_type: "raspberrypi5_64",
            booted: "meteor-os-1",
            version: "1.0",
          },
        },
      },
    };
    expect(osUpdateSupport(device)).toBe(
      "Supported: A/B (Mender), board raspberrypi5_64, runs meteor-os-1 (1.0)",
    );
  });
  it("shows an OS update in progress", () => {
    const device = { metadata: { capabilities: { os: { engine: "kairos", phase: "verifying" } } } };
    expect(osUpdateSupport(device)).toBe("Supported: A/B (Kairos), now checking the new OS");
  });
  it("says a stock image cannot take OS updates", () => {
    expect(osUpdateSupport({ metadata: { capabilities: { os_updates: false } } })).toMatch(
      /^Not supported: stock OS image/,
    );
  });
  it("is unknown for an agent that does not report it", () => {
    expect(osUpdateSupport({ metadata: { capabilities: { docker: true } } })).toMatch(/^Unknown/);
    expect(osUpdateSupport(undefined)).toMatch(/^Unknown/);
  });
});
