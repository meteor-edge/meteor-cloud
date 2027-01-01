import { describe, expect, it } from "vitest";

import { isAtLeast } from "@/lib/versions";

describe("isAtLeast", () => {
  it("compares release versions", () => {
    expect(isAtLeast("0.5.22", "0.5.22")).toBe(true);
    expect(isAtLeast("0.5.23", "0.5.22")).toBe(true);
    expect(isAtLeast("0.10.0", "0.9.9")).toBe(true);
    expect(isAtLeast("0.5.21", "0.5.22")).toBe(false);
    expect(isAtLeast("v0.5.22+abc", "0.5.22")).toBe(true);
  });

  it("counts a pre-release as older than its release", () => {
    expect(isAtLeast("0.5.22-dev.1", "0.5.22")).toBe(false);
    expect(isAtLeast("0.5.22", "0.5.22-dev.1")).toBe(true);
  });

  it("is false for what it cannot read", () => {
    expect(isAtLeast("dev", "0.5.22")).toBe(false);
    expect(isAtLeast("0.5.22", "")).toBe(false);
  });
});
