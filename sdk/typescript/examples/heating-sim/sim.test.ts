import { describe, expect, it } from "vitest";
import { HeatPump, messageId, METRICS_STREAM } from "./sim.ts";

describe("heating simulator", () => {
  it("uses the same message ids as the Python simulator", () => {
    // uuid.uuid5(NAMESPACE, "dev-1/heating.metrics/2026-12-19T10:00:00+00:00") in sim.py
    expect(messageId("dev-1", METRICS_STREAM, new Date("2026-12-19T10:00:00Z"))).toBe("cd80598f-c336-52e2-9af9-13b3fced27f5");
  });

  it("stays plausible for two days", () => {
    const start = new Date("2026-12-19T00:00:00Z");
    for (let index = 0; index < 5; index++) {
      const pump = new HeatPump(`device-${index}`, index, start, false);
      let starts = 0;
      for (let t = start.getTime() + 60_000; t < start.getTime() + 48 * 3600_000; t += 60_000) {
        const [r, change] = pump.step(new Date(t));
        if (change === "compressor_start") starts++;
        expect(r.room_temperature_c).toBeGreaterThan(5);
        expect(r.room_temperature_c).toBeLessThan(35);
        expect(r.power_kw).toBeGreaterThanOrEqual(0);
        expect(r.power_kw).toBeLessThanOrEqual(6.1);
        expect(r.phases.l1 + r.phases.l2 + r.phases.l3).toBe(Math.round(r.power_kw * 1000));
      }
      expect(starts, `device ${index}`).toBeGreaterThan(0);
    }
  });
});
