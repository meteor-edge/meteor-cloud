import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { AppAddressPicker } from "@/components/fleet/AppAddressPicker";

vi.mock("@/api/fleet", async () => {
  const actual = await vi.importActual<typeof import("@/api/fleet")>("@/api/fleet");
  return { ...actual, suggestHostname: vi.fn(), checkHostname: vi.fn() };
});

import { checkHostname, suggestHostname } from "@/api/fleet";

const suggestMock = vi.mocked(suggestHostname);
const checkMock = vi.mocked(checkHostname);
const DOMAIN = "meteor-edge.com";
const SUFFIX = `-k7m2x.${DOMAIN}`;

function renderPicker(appName = "Shop") {
  const onChange = vi.fn();
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const ui = (name: string) => (
    <QueryClientProvider client={client}>
      <AppAddressPicker
        token="t"
        organizationId="org-1"
        deviceId="dev-1"
        appName={name}
        onChange={onChange}
      />
    </QueryClientProvider>
  );
  const { rerender } = render(ui(appName));
  return { onChange, rename: (name: string) => rerender(ui(name)) };
}

const input = () => screen.getByRole("textbox", { name: "Name in the address" });

describe("AppAddressPicker", () => {
  beforeEach(() => {
    suggestMock.mockReset();
    checkMock.mockReset();
    suggestMock.mockImplementation(async (_t, _o, _d, app) => {
      const name = app === "team/Shop" ? "shop" : app; // The server makes the name.
      return {
        apps_domain: DOMAIN,
        name,
        hostname: `${name}${SUFFIX}`,
        available: true,
        device_public_id: "k7m2x",
      };
    });
    checkMock.mockImplementation(async (_t, _o, _d, hostname) =>
      hostname === `taken${SUFFIX}`
        ? {
            hostname,
            available: false,
            reason: "taken",
            message: "This address is already in use.",
          }
        : { hostname, available: true, reason: "available", message: "Available." },
    );
  });

  it("shows one textbox, filled in with the app name", async () => {
    const { onChange } = renderPicker("team/Shop");
    expect(await screen.findByText(SUFFIX)).toBeInTheDocument();
    expect(input()).toHaveValue("shop");
    expect(screen.getAllByRole("textbox")).toHaveLength(1);
    expect(screen.queryByRole("radio")).not.toBeInTheDocument();
    await waitFor(() => expect(onChange).toHaveBeenLastCalledWith(`shop${SUFFIX}`));
    expect(screen.getByText("Available.")).toBeInTheDocument();
  });

  it("fills in the next free name when the app name is taken", async () => {
    suggestMock.mockResolvedValue({
      apps_domain: DOMAIN,
      name: "shop-2",
      hostname: `shop-2${SUFFIX}`,
      available: true,
      device_public_id: "k7m2x",
    });
    const { onChange } = renderPicker();
    await waitFor(() => expect(input()).toHaveValue("shop-2"));
    expect(onChange).toHaveBeenLastCalledWith(`shop-2${SUFFIX}`);
  });

  it("checks a name the user types and only accepts it when available", async () => {
    const { onChange } = renderPicker();
    await screen.findByText(SUFFIX);
    await userEvent.clear(input());
    await waitFor(() => expect(onChange).toHaveBeenLastCalledWith(null));
    await userEvent.type(input(), "taken");
    expect(await screen.findByText(/already in use/i)).toBeInTheDocument();
    expect(onChange).toHaveBeenLastCalledWith(null);

    await userEvent.clear(input());
    await userEvent.type(input(), "hello");
    await waitFor(() => expect(onChange).toHaveBeenLastCalledWith(`hello${SUFFIX}`));
  });

  it("follows the app name until the user edits the address", async () => {
    const { onChange, rename } = renderPicker("shop");
    await waitFor(() => expect(onChange).toHaveBeenLastCalledWith(`shop${SUFFIX}`));
    rename("cafe");
    // Not the old name's address while the new one is looked up.
    expect(onChange).toHaveBeenLastCalledWith(null);
    await waitFor(() => expect(onChange).toHaveBeenLastCalledWith(`cafe${SUFFIX}`));

    await userEvent.clear(input());
    await userEvent.type(input(), "mine");
    rename("bakery");
    expect(input()).toHaveValue("mine");
    await waitFor(() => expect(onChange).toHaveBeenLastCalledWith(`mine${SUFFIX}`));
  });

  it("starts empty without an app name", async () => {
    const { onChange } = renderPicker("");
    expect(await screen.findByText(SUFFIX)).toBeInTheDocument();
    expect(input()).toHaveValue("");
    expect(onChange).toHaveBeenLastCalledWith(null);
  });

  it("says so when the address cannot be checked", async () => {
    suggestMock.mockRejectedValue(new Error("offline"));
    const { onChange } = renderPicker();
    expect(await screen.findByText(/Could not check the address/)).toBeInTheDocument();
    expect(onChange).toHaveBeenLastCalledWith(null);
  });
});
