import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { DeviceResourceMeters } from "@/components/fleet/DeviceResourceMeters";

describe("DeviceResourceMeters", () => {
  it("renders nothing when the device never sent metrics", () => {
    const { container } = render(<DeviceResourceMeters metrics={null} />);
    expect(container).toBeEmptyDOMElement();
  });

  it("shows healthy meters for normal load", () => {
    render(
      <DeviceResourceMeters
        metrics={{
          cpu_percent: 18.4,
          memory_percent: 42.1,
          disk_percent: 35.7,
          temperature_c: 49.2,
        }}
        updatedAt="10/31/2026, 10:55:33 AM"
      />,
    );

    expect(screen.getByText("Live resources")).toBeInTheDocument();
    expect(screen.getByText("Updated 10/31/2026, 10:55:33 AM")).toBeInTheDocument();
    expect(screen.getByRole("progressbar", { name: "CPU" })).toHaveAttribute(
      "aria-valuetext",
      "18.4% (Healthy)",
    );
    expect(screen.getAllByText("Healthy")).toHaveLength(4);
  });

  it("shows remaining disk space next to usage when the agent reports bytes", () => {
    render(
      <DeviceResourceMeters
        metrics={{
          cpu_percent: 18.4,
          memory_percent: 42.1,
          disk_percent: 35.7,
          disk_used_bytes: 3570,
          disk_total_bytes: 10000,
          temperature_c: 49.2,
        }}
      />,
    );

    expect(screen.getByRole("progressbar", { name: "Disk" })).toHaveAttribute(
      "aria-valuetext",
      "35.7% (Healthy)",
    );
    expect(screen.getByText("6.3 KB free of 9.8 KB")).toBeInTheDocument();
  });

  it("marks elevated and critical levels with brand tones", () => {
    render(
      <DeviceResourceMeters
        metrics={{
          cpu_percent: 78,
          memory_percent: 93,
          disk_percent: 12,
          temperature_c: 81,
        }}
      />,
    );

    expect(screen.getByRole("progressbar", { name: "CPU" })).toHaveAttribute(
      "aria-valuetext",
      "78.0% (Elevated)",
    );
    expect(screen.getByRole("progressbar", { name: "Memory" })).toHaveAttribute(
      "aria-valuetext",
      "93.0% (Critical)",
    );
    expect(screen.getByRole("progressbar", { name: "Temperature" })).toHaveAttribute(
      "aria-valuetext",
      "81.0 °C (Critical)",
    );
    expect(screen.getByText("Elevated")).toBeInTheDocument();
    expect(screen.getAllByText("Critical")).toHaveLength(2);
  });

  it("shows a muted tile, not a gauge, for readings that have no value", () => {
    render(<DeviceResourceMeters metrics={{ cpu_percent: 12 }} unsupported={{}} />);
    expect(screen.getByRole("progressbar", { name: "CPU" })).toBeInTheDocument();
    expect(screen.queryByRole("progressbar", { name: "Memory" })).not.toBeInTheDocument();
    expect(screen.getAllByText("Waiting for the next report.")).toHaveLength(3);
  });

  it("gives the device's reason for a reading it cannot send", () => {
    render(
      <DeviceResourceMeters
        metrics={{ cpu_percent: 12, memory_percent: 40, disk_percent: 50, temperature_c: null }}
        unsupported={{ temperature: "No temperature sensor found on this device." }}
      />,
    );
    expect(screen.queryByRole("progressbar", { name: "Temperature" })).not.toBeInTheDocument();
    expect(screen.getByText("Not available on this device.")).toBeInTheDocument();
    expect(screen.getByText("No temperature sensor found on this device.")).toBeInTheDocument();
  });

  it("asks to update an agent that does not say what it supports", () => {
    render(<DeviceResourceMeters metrics={{ cpu_percent: 12, temperature_c: null }} />);
    expect(screen.getAllByText(/Update the agent to see what this device supports/)).toHaveLength(
      3,
    );
  });
});
