import { describe, expect, it } from "vitest";

import type { Panel } from "@/api/dashboards";

import {
  addDays,
  formatDays,
  isComplete,
  keptFor,
  oldestDay,
  rangeFromParams,
  rangeRequest,
  rangeToParams,
  toDay,
} from "./dashboardRange";

const read = (search: string) => rangeFromParams(new URLSearchParams(search));
const showing = (...sources: ("device" | "app")[]) =>
  [{ metrics: sources.map((source) => ({ source })) }] as unknown as Panel[];

describe("the range in the address", () => {
  it("is a usual range or two days, else the last 24 hours", () => {
    expect(read("range=7d")).toBe("7d");
    expect(read("from=2026-11-01&to=2026-11-03")).toEqual({ from: "2026-11-01", to: "2026-11-03" });
    for (const bad of [
      "",
      "range=5y",
      "from=2026-11-01",
      "from=2026-11-03&to=2026-11-01",
      "from=2026-13-01&to=2026-13-02",
      "from=x&to=y",
      "from=2026-02-31&to=2026-03-01",
      "from=NaN-NaN-NaN&to=NaN-NaN-NaN",
      "from=2026-01-01&to=9999-12-31",
    ]) {
      expect(read(bad)).toBe("24h");
    }
  });

  it("replaces the one before and keeps the device", () => {
    const params = rangeToParams(new URLSearchParams("device=d&range=7d"), {
      from: "2026-11-01",
      to: "2026-11-03",
    });
    expect(params.toString()).toBe("device=d&from=2026-11-01&to=2026-11-03");
    expect(rangeToParams(params, "1h").toString()).toBe("device=d&range=1h");
  });
});

describe("days", () => {
  it("cover whole days, also over a month's end", () => {
    expect(addDays("2026-02-28", 1)).toBe("2026-03-01");
    expect(rangeRequest({ from: "2026-02-28", to: "2026-02-28" })).toEqual({
      start: new Date(2026, 1, 28).toISOString(),
      end: new Date(2026, 2, 1).toISOString(),
    });
  });

  it("are complete only with data up to the end of the last one", () => {
    const day = { from: "2026-02-28", to: "2026-02-28" };
    // Asked for just before midnight, answered after it.
    expect(isComplete(day, new Date(2026, 1, 28, 23, 59).toISOString())).toBe(false);
    expect(isComplete(day, new Date(2026, 2, 1).toISOString())).toBe(true);
    expect(isComplete(day, undefined)).toBe(false);
    expect(isComplete("24h", new Date().toISOString())).toBe(false);
  });
});

describe("how long data is kept", () => {
  const retention = { device_days: 730, device_minute_days: 30, app_days: 90 };

  it("follows what the panels show", () => {
    expect(keptFor(retention, showing("app"))).toEqual({
      days: 90,
      text: "Data is kept for 90 days.",
    });
    expect(keptFor(retention, showing("device")).days).toBe(730);
    const both = {
      days: 730,
      text: "Device readings are kept for 2 years, app data for 90 days.",
    };
    expect(keptFor(retention, showing("app", "device"))).toEqual(both);
    expect(keptFor(retention, [])).toEqual(both);
  });

  it("can be forever", () => {
    const kept = keptFor({ ...retention, app_days: null }, showing("app", "device"));
    expect(kept.days).toBeNull();
    expect(kept.text).toContain("app data without a time limit");
    // One range reaches at most ten years back, or the server refuses it.
    expect(oldestDay(null)).toBe(addDays(toDay(new Date()), -3649));
    expect(oldestDay(5475)).toBe(oldestDay(null));
  });

  it("counts today as the last kept day", () => {
    expect(oldestDay(1)).toBe(toDay(new Date()));
    expect(formatDays(365)).toBe("1 year");
    expect(formatDays(1)).toBe("1 day");
  });
});
