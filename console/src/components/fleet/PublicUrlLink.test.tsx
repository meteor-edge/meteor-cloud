import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { PublicUrlLink } from "@/components/fleet/PublicUrlLink";

const endpoint = {
  hostname: "shop-2b7e0b.acme.example.com",
  public_url: "https://shop-2b7e0b.acme.example.com",
};

describe("PublicUrlLink", () => {
  it.each(["ready", null, undefined] as const)(
    "links when the certificate status is %s",
    (status) => {
      render(<PublicUrlLink endpoint={{ ...endpoint, certificate_status: status }} />);
      expect(screen.getByRole("link", { name: endpoint.hostname })).toHaveAttribute(
        "href",
        endpoint.public_url,
      );
      expect(screen.queryByText(/HTTPS/)).not.toBeInTheDocument();
    },
  );

  it.each([
    ["pending", /Setting up HTTPS/],
    ["delayed", /HTTPS is taking longer than usual/],
  ] as const)("shows the address without a link while %s", (status, message) => {
    render(<PublicUrlLink endpoint={{ ...endpoint, certificate_status: status }} />);
    expect(screen.queryByRole("link")).not.toBeInTheDocument();
    expect(screen.getByText(endpoint.hostname)).toBeInTheDocument();
    expect(screen.getByText(message)).toBeInTheDocument();
  });
});
