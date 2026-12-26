import { describe, expect, it } from "vitest";

import type { PanelData } from "@/api/dashboards";

import { chartGroups, formatReading, groupSpec, panelCsv } from "./dashboards";

const point = (
  avg: number,
  min = avg,
  max = avg,
): PanelData["series"][number]["points"][number] => ({
  t: "2026-12-25T10:00:00Z",
  avg,
  min,
  max,
  count: 1,
});

const data = (over: Partial<PanelData>): PanelData => ({
  range: "24h",
  start: "2026-12-24T12:00:00Z",
  end: "2026-12-25T12:00:00Z",
  bucket_seconds: 300,
  metrics: [
    {
      label: "Temperature",
      unit: "°C",
      application_name: "Heating",
      devices: 2,
      aggregate: null,
      highest: null,
      lowest: null,
    },
  ],
  devices_total: 2,
  devices_reporting: 2,
  devices_shown: 2,
  series: [],
  value: null,
  rows: [],
  ...over,
});

const line = (metric: number, device: string | null, ...points: ReturnType<typeof point>[]) => ({
  metric,
  device_id: device,
  device_name: device ?? "",
  points,
});

describe("chartGroups", () => {
  it("names lines after their device when there is one metric", () => {
    const [group] = chartGroups(
      data({ series: [line(0, "pump-1", point(1)), line(0, "pump-2", point(2))] }),
    );
    expect(group.lines.map((l) => l.name)).toEqual(["pump-1", "pump-2"]);
    expect(group.lines.map((l) => l.color)).toEqual(["var(--series-1)", "var(--series-2)"]);
  });

  it("never puts different units on one axis", () => {
    const groups = chartGroups(
      data({
        metrics: [
          {
            label: "Temperature",
            unit: "°C",
            application_name: "",
            devices: 2,
            aggregate: null,
            highest: null,
            lowest: null,
          },
          {
            label: "Speed",
            unit: "rpm",
            application_name: "",
            devices: 2,
            aggregate: null,
            highest: null,
            lowest: null,
          },
          {
            label: "Outside",
            unit: "°C",
            application_name: "",
            devices: 2,
            aggregate: null,
            highest: null,
            lowest: null,
          },
        ],
        series: [
          line(0, "pump-1", point(20)),
          line(1, "pump-1", point(1500)),
          line(2, "pump-1", point(5)),
        ],
      }),
    );
    expect(groups.map((g) => [g.unit, g.lines.map((l) => l.name)])).toEqual([
      ["°C", ["Temperature", "Outside"]],
      ["rpm", ["Speed"]],
    ]);
  });

  it("names metric and device when both differ", () => {
    const [group] = chartGroups(
      data({
        metrics: [
          {
            label: "Inside",
            unit: "°C",
            application_name: "",
            devices: 2,
            aggregate: null,
            highest: null,
            lowest: null,
          },
          {
            label: "Outside",
            unit: "°C",
            application_name: "",
            devices: 2,
            aggregate: null,
            highest: null,
            lowest: null,
          },
        ],
        series: [line(0, "a", point(1)), line(1, "b", point(2))],
      }),
    );
    expect(group.lines.map((l) => l.name)).toEqual(["Inside · a", "Outside · b"]);
  });

  it("keeps a temperature and a speed apart when no unit is shown", () => {
    const [metric] = data({}).metrics;
    const groups = chartGroups(
      data({
        metrics: [
          { ...metric, unit: "", base_unit: "°C" },
          { ...metric, label: "Speed", unit: "", base_unit: "Hz" },
        ],
        series: [line(0, "a", point(40)), line(1, "a", point(3000))],
      }),
    );
    expect(groups.map((g) => [g.label, g.unit])).toEqual([
      ["Temperature", ""],
      ["Speed", ""],
    ]);
  });

  it("fits the axis to what is drawn: the band for one line, averages for several", () => {
    const wide = point(20, 0, 100);
    const one = groupSpec(chartGroups(data({ series: [line(0, "a", wide)] }))[0]);
    const two = groupSpec(
      chartGroups(data({ series: [line(0, "a", wide), line(0, "b", point(21))] }))[0],
    );
    expect(one.domain![1]).toBeGreaterThanOrEqual(100);
    expect(two.domain![1]).toBeLessThan(30);
  });
});

describe("panelCsv", () => {
  it("writes a row per point and guards against formulas", () => {
    const csv = panelCsv(data({ series: [line(0, "=cmd,1", point(1, 0, 2))] }));
    expect(csv).toBe(
      "time,device,metric,value,lowest,highest\r\n" +
        '2026-12-25T10:00:00Z,"\'=cmd,1",Temperature (°C),1,0,2\r\n',
    );
  });

  it("writes the value of a number panel, also without a trend", () => {
    const value = { value: 21.5, at: "2026-12-25T11:59:00Z" };
    expect(panelCsv(data({ value }))).toBe(
      "time,device,metric,value,lowest,highest\r\n" +
        "2026-12-25T11:59:00Z,,Temperature (°C),21.5,,\r\n",
    );
    const trend = panelCsv(data({ value, series: [line(0, "pump-1", point(1, 0, 2))] }));
    expect(trend.split("\r\n")[2]).toBe("2026-12-25T11:59:00Z,pump-1,Temperature (°C),21.5,,");
  });

  it("counts the devices of each metric by itself", () => {
    const metric = { ...data({}).metrics[0], aggregate: "total" as const, unit: "" };
    const csv = panelCsv(
      data({
        metrics: [
          { ...metric, label: "Power", devices: 1 },
          { ...metric, label: "Energy", devices: 1 },
        ],
        series: [line(0, null, point(5)), line(1, null, { ...point(9), devices: 2 })],
      }),
    );
    expect(csv).toContain(",Total of 1 device,Power,");
    expect(csv).toContain(",Total of 2 devices,Energy,");
  });

  it("writes a row per device for a table", () => {
    const csv = panelCsv(
      data({
        rows: [
          {
            device_id: "1",
            device_name: "pump-1",
            values: [{ value: -4, at: "2026-12-25T10:00:00Z" }],
          },
          { device_id: "2", device_name: "pump-2", values: [null] },
        ],
      }),
    );
    expect(csv).toBe(
      "device,Temperature (°C),Temperature time\r\npump-1,-4,2026-12-25T10:00:00Z\r\npump-2,,\r\n",
    );
  });
});

describe("formatReading", () => {
  it.each([
    [0.004, "bar", "0.004 bar"],
    [12.04, "V", "12.04 V"],
    [73.42, "%", "73.4%"],
    [1450.26, "", "1450.3"],
    [2_500_000, "B", "2.5 MB"],
    [0, "°C", "0 °C"],
  ])("%s %s reads %s", (value, unit, text) => {
    expect(formatReading(value, unit)).toBe(text);
  });
});
