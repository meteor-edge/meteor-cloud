import { describe, expect, it } from "vitest";

import { deviceOsEngine, osPhaseLabel, skipsOsRelease } from "@/lib/osUpdate";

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

describe("skipsOsRelease", () => {
  const ab = (engine: string) => ({ metadata: { capabilities: { os: { engine } } } });

  it("keeps devices running the release's engine", () => {
    expect(skipsOsRelease(ab("mender"), { engine: "mender" })).toBe(false);
    expect(skipsOsRelease(ab("mender"), {})).toBe(false);
    expect(skipsOsRelease(ab("kairos"), { engine: "kairos" })).toBe(false);
  });

  it("skips stock devices, silent devices and other engines", () => {
    expect(
      skipsOsRelease({ metadata: { capabilities: { docker: true } } }, { engine: "mender" }),
    ).toBe(true);
    expect(skipsOsRelease({ metadata: null }, { engine: "mender" })).toBe(true);
    expect(skipsOsRelease(ab("kairos"), { engine: "mender" })).toBe(true);
    expect(deviceOsEngine(ab("mender"))).toBe("mender");
  });
});
