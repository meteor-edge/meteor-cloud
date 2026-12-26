import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it } from "vitest";

import type { ChartGroup } from "@/lib/dashboards";

import { LineChart } from "./LineChart";

const chart = (from: number) => {
  const points = [0, 1, 2].map((i) => {
    const value = from + i;
    const t = new Date(Date.UTC(2026, 11, 25, 12, value)).toISOString();
    return { t, avg: value, min: value, max: value };
  });
  const group = {
    label: "Power",
    unit: "W",
    lines: [{ key: "a", name: "pump-1", color: "red", points }],
  } as unknown as ChartGroup;
  return (
    <LineChart
      group={group}
      start={points[0].t}
      end="2026-12-25T12:10:00Z"
      bucketSeconds={60}
      period="the last 10m"
    />
  );
};

it("keeps the time being read when newer data arrives", () => {
  const { rerender } = render(chart(0));
  fireEvent.keyDown(screen.getByRole("group"), { key: "ArrowLeft" });
  expect(screen.getByRole("status")).toHaveTextContent("1 W");
  rerender(chart(1)); // the first point left, a new one came
  expect(screen.getByRole("status")).toHaveTextContent("1 W");
});
