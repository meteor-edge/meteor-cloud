import { useState } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { getDevice, listDevices, type Device } from "@/api/fleet";
import { DevicePicker } from "@/components/fleet/DevicePicker";

vi.mock("@/api/fleet", () => ({
  listDevices: vi.fn(),
  getDevice: vi.fn(),
}));

function device(n: number, extra: Partial<Device> = {}): Device {
  return {
    id: `dev-${n}`,
    name: `pi-${String(n).padStart(3, "0")}`,
    status: n % 2 ? "online" : "offline",
    is_enabled: true,
    hostname: `host-${n}`,
    ...extra,
  } as Device;
}

/** A fleet of ``count`` devices, answered 50 at a time like the API. */
function fleet(count: number) {
  const all = Array.from({ length: count }, (_, i) => device(i + 1));
  vi.mocked(listDevices).mockImplementation(async (_token, _org, params = {}) => {
    const matching = all.filter(
      (d) =>
        (!params.search || d.name.includes(params.search)) &&
        (!params.status || d.status === params.status),
    );
    const page = params.page ?? 1;
    const size = params.page_size ?? 20;
    return {
      items: matching.slice((page - 1) * size, page * size),
      total: matching.length,
      page,
      page_size: size,
    };
  });
}

function Harness({
  initial = [],
  single,
  compact,
  floating,
  onChange,
}: {
  initial?: string[];
  single?: boolean;
  compact?: boolean;
  floating?: boolean;
  onChange?: (ids: string[], devices: Device[]) => void;
}) {
  const [value, setValue] = useState(initial);
  return (
    <DevicePicker
      token="t"
      organizationId="org-1"
      label="Devices"
      single={single}
      compact={compact}
      floating={floating}
      value={value}
      onChange={(ids, devices) => {
        setValue(ids);
        onChange?.(ids, devices);
      }}
    />
  );
}

function renderPicker(props: Parameters<typeof Harness>[0] = {}) {
  render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      <Harness {...props} />
    </QueryClientProvider>,
  );
}

describe("DevicePicker", () => {
  beforeEach(() => {
    vi.mocked(listDevices).mockReset();
    vi.mocked(getDevice).mockReset();
  });

  it("loads a long fleet 50 at a time", async () => {
    fleet(120);
    renderPicker();
    expect(await screen.findByText("120 devices")).toBeInTheDocument();
    expect(screen.getAllByRole("option")).toHaveLength(50);
    fireEvent.click(screen.getByRole("button", { name: "Show more (70 left)" }));
    await waitFor(() => expect(screen.getAllByRole("option")).toHaveLength(100));
    expect(vi.mocked(listDevices).mock.lastCall?.[2]).toMatchObject({ page: 2, page_size: 50 });
  });

  it("searches on the server and filters by status", async () => {
    fleet(30);
    renderPicker();
    await screen.findByText("30 devices");
    fireEvent.change(screen.getByRole("searchbox", { name: "Devices" }), {
      target: { value: "pi-01" },
    });
    expect(await screen.findByText("10 devices match")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Online" }));
    expect(await screen.findByText("5 devices match")).toBeInTheDocument();
    expect(vi.mocked(listDevices).mock.lastCall?.[2]).toMatchObject({
      search: "pi-01",
      status: "online",
    });
  });

  it("picks several devices, hands back what it knows of them, and selects all shown", async () => {
    fleet(3);
    const onChange = vi.fn();
    renderPicker({ onChange });
    fireEvent.click(await screen.findByRole("option", { name: "pi-002" }));
    expect(onChange).toHaveBeenLastCalledWith(
      ["dev-2"],
      [expect.objectContaining({ id: "dev-2" })],
    );
    expect(screen.getByRole("option", { name: "pi-002" })).toHaveAttribute("aria-selected", "true");
    expect(screen.getByRole("button", { name: "Remove pi-002" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Select shown (3)" }));
    expect(onChange.mock.lastCall?.[0]).toEqual(["dev-2", "dev-1", "dev-3"]);
    fireEvent.click(screen.getByRole("button", { name: "Clear all" }));
    expect(onChange.mock.lastCall?.[0]).toEqual([]);
  });

  it("names chosen devices it has not loaded, and counts the rest", async () => {
    fleet(0);
    vi.mocked(getDevice).mockImplementation(async (_t, _o, id) => device(Number(id.slice(4))));
    renderPicker({ initial: Array.from({ length: 10 }, (_, i) => `dev-${500 + i}`) });
    expect(await screen.findByText("pi-500")).toBeInTheDocument();
    expect(screen.getByText("+2 more")).toBeInTheDocument();
  });

  it("in single mode shows the chosen device instead of the list", async () => {
    fleet(3);
    renderPicker({ single: true });
    fireEvent.click(await screen.findByRole("option", { name: "pi-001" }));
    expect(screen.queryByRole("listbox")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Remove pi-001" }));
    expect(await screen.findByRole("listbox")).toBeInTheDocument();
  });

  it("compact keeps the list closed until the search box is used", async () => {
    fleet(3);
    renderPicker({ single: true, compact: true });
    const box = screen.getByRole("searchbox", { name: "Devices" });
    expect(screen.queryByRole("listbox")).toBeNull();
    fireEvent.focus(box);
    expect(await screen.findByRole("option", { name: "pi-003" })).toBeInTheDocument();
  });

  it("compact stays open while its own buttons are clicked", async () => {
    fleet(3);
    renderPicker({ single: true, compact: true });
    fireEvent.focus(screen.getByRole("searchbox", { name: "Devices" }));
    const online = await screen.findByRole("button", { name: "Online" });
    expect(fireEvent.mouseDown(online)).toBe(false); // the search box keeps focus
    fireEvent.click(online);
    expect(await screen.findByText("2 devices match")).toBeInTheDocument();
  });

  it("floating opens over the form, and closes with Escape", async () => {
    fleet(3000);
    renderPicker({ floating: true });
    expect(screen.queryByRole("listbox")).toBeNull();
    const box = screen.getByRole("searchbox", { name: "Devices" });
    fireEvent.focus(box);
    fireEvent.click(await screen.findByRole("option", { name: "pi-003" }));
    expect(screen.getAllByRole("option")).toHaveLength(50);
    expect(screen.getByText(/3,000 devices · 1 chosen/)).toBeInTheDocument();
    fireEvent.keyDown(box, { key: "Escape" });
    expect(screen.queryByRole("listbox")).toBeNull();
    expect(screen.getByText("pi-003")).toBeInTheDocument();
  });

  it("lists a device once when pages overlap", async () => {
    const page1 = Array.from({ length: 50 }, (_, i) => device(i + 1));
    vi.mocked(listDevices)
      .mockResolvedValueOnce({ items: page1, total: 60, page: 1, page_size: 50 })
      .mockResolvedValueOnce({
        items: [device(50), device(51)],
        total: 60,
        page: 2,
        page_size: 50,
      });
    renderPicker();
    fireEvent.click(await screen.findByRole("button", { name: /Show more/ }));
    await screen.findByRole("option", { name: "pi-051" });
    expect(screen.getAllByRole("option", { name: "pi-050" })).toHaveLength(1);
  });
});
