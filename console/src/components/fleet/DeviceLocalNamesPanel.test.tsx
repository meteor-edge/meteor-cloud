import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { DeviceLocalNamesPanel } from "./DeviceLocalNamesPanel";

describe("DeviceLocalNamesPanel", () => {
  it("shows the local name, the lookup name and the IP", () => {
    render(
      <DeviceLocalNamesPanel
        device={{
          local_ip: "192.168.1.40",
          local_name: "meteor-k7m2x.local",
          lan_dns_name: "k7m2x.lan.example.com",
        }}
      />,
    );
    expect(screen.getByText("meteor-k7m2x.local")).toBeInTheDocument();
    expect(screen.getByText("k7m2x.lan.example.com")).toHaveAttribute(
      "title",
      "k7m2x.lan.example.com",
    );
    expect(screen.getByText("192.168.1.40")).toBeInTheDocument();
  });

  it("says when the server has no lookup zone", () => {
    render(
      <DeviceLocalNamesPanel
        device={{ local_ip: null, local_name: "meteor-k7m2x.local", lan_dns_name: null }}
      />,
    );
    expect(screen.getByText(/LAN_DNS_ZONE is not set/)).toBeInTheDocument();
  });
});
