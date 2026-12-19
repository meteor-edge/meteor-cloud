import { describe, expect, it } from "vitest";
import type { Command } from "@meteorcloud/sdk";
import { Thermostat } from "./thermostat.ts";

const cmd = (payload: Record<string, unknown>) => ({ payload, issuedBy: "app:dashboard" }) as Command;

describe("thermostat example", () => {
  it("sets the setpoint and refuses values out of range", () => {
    const t = new Thermostat();
    expect(t.setSetpoint(cmd({ setpoint_c: 22 }))).toEqual({ setpoint_c: 22 });
    expect(t.setpointC).toBe(22);
    expect(() => t.setSetpoint(cmd({ setpoint_c: 50 }))).toThrow(/5 to 30/);
    expect(() => t.setSetpoint(cmd({}))).toThrow();
  });

  it("warns about cold rooms", () => {
    const t = new Thermostat();
    expect(t.check("dev-1", 18.5)).toContain("too cold");
    expect(t.check("dev-1", 19.5)).toBeUndefined();
  });
});
