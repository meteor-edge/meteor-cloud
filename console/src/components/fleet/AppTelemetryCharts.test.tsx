import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import * as dashboardsApi from "@/api/dashboards";
import * as appApi from "@/api/fleet/appTelemetry";
import { ApiError } from "@/api/http";
import { AppTelemetryCharts } from "@/components/fleet/AppTelemetryCharts";
import { fieldSpec, formatAxisValue } from "@/lib/telemetry";

vi.mock("@/api/dashboards", () => ({
  listDashboards: vi.fn(),
  getDashboard: vi.fn(),
  createDashboard: vi.fn(),
  updateDashboard: vi.fn(),
}));
vi.mock("@/api/fleet/appTelemetry", () => ({
  getDeviceAppStreams: vi.fn(),
  getDeviceAppTelemetry: vi.fn(),
  downloadDeviceAppTelemetryCsv: vi.fn(),
}));

const start = "2026-12-18T10:00:00Z";
const end = "2026-12-18T11:00:00Z";

function point(minute: number, avg: number) {
  const t = new Date(Date.parse(start) + minute * 60_000).toISOString();
  return { t, avg, min: avg - 1, max: avg + 1, count: 1 };
}

function metric(name: string, overrides: Partial<appApi.AppMetric> = {}): appApi.AppMetric {
  return { name, label: name, unit: "", value: 1, at: end, ...overrides };
}

const metrics = [
  metric("soc_percent", { label: "Soc", unit: "%", value: 87.4 }),
  metric("phases.l1", { label: "Phases l1", value: null, at: null }),
];

function stream(overrides: Partial<appApi.AppStream> = {}): appApi.AppStream {
  return {
    application_id: "app-1",
    application: "energy",
    application_name: "Energy monitor",
    stream: "energy.metrics",
    fields: ["soc_percent", "phases.l1"],
    metrics,
    more_fields: 0,
    last_seen: end,
    ...overrides,
  };
}

function renderCharts(canManageDashboards = false) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <MemoryRouter>
      <QueryClientProvider client={client}>
        <AppTelemetryCharts
          token="t"
          organizationId="org"
          deviceId="dev"
          canManageDashboards={canManageDashboards}
        />
      </QueryClientProvider>
    </MemoryRouter>,
  );
}

describe("AppTelemetryCharts", () => {
  beforeEach(() => {
    vi.mocked(appApi.getDeviceAppStreams).mockReset();
    vi.mocked(appApi.getDeviceAppTelemetry).mockReset();
    vi.mocked(appApi.downloadDeviceAppTelemetryCsv).mockReset();
  });
  afterEach(cleanup);

  function answer(streams: appApi.AppStream[], more_streams = 0) {
    vi.mocked(appApi.getDeviceAppStreams).mockResolvedValue({
      device_id: "dev",
      range: "24h",
      since: start,
      streams,
      more_streams,
    });
    vi.mocked(appApi.getDeviceAppTelemetry).mockImplementation(async (_t, _o, _d, params) => ({
      device_id: "dev",
      application_id: params.applicationId,
      stream: params.stream,
      range: params.range,
      start,
      end,
      bucket_seconds: 60,
      series: [{ name: params.fields[0], points: [point(0, 80), point(1, 87)] }],
    }));
  }
  const press = {
    application_id: "app-2",
    application: "press",
    application_name: "A press",
  };

  it("lists every metric by app and opens nothing by itself", async () => {
    answer(
      [
        stream(),
        stream({
          ...press,
          stream: "press.metrics",
          metrics: [metric("motor_temp_c", { label: "Motor temp", unit: "°C", value: 61 })],
        }),
        stream({
          ...press,
          stream: "press.alerts",
          metrics: [metric("level", { label: "Level" }), metric("temp", { label: "Motor temp" })],
        }),
        stream({ application_id: "app-3", application: "old", application_name: "Removed app" }),
      ],
      1,
    );
    renderCharts();
    await screen.findByRole("region", { name: "A press" });
    // One group per app, by name, whichever sent data last. Removed apps come last.
    expect(screen.getAllByRole("region").map((r) => r.getAttribute("aria-label"))).toEqual([
      "A press",
      "Energy monitor",
      "old",
    ]);
    expect(
      screen.getByRole("button", { name: /^Motor temp · press.metrics.*61 °C/ }),
    ).toBeVisible();
    expect(screen.getByRole("button", { name: /^Level 1/ })).toBeVisible();
    expect(screen.getAllByRole("button", { name: /^Soc.*87\.4%/ })).toHaveLength(2);
    expect(screen.getByRole("status")).toHaveTextContent("7 metrics");
    expect(screen.getByText("1 older stream not shown.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { expanded: true })).not.toBeInTheDocument();
    expect(appApi.getDeviceAppTelemetry).not.toHaveBeenCalled();
  });

  it("finds a metric by any word of its name, stream or app", async () => {
    answer([
      stream(),
      stream({
        ...press,
        stream: "press.metrics",
        metrics: [metric("motor_temp_c", { label: "Motor temp" }), metric("rpm", { label: "Rpm" })],
      }),
    ]);
    renderCharts();
    const search = await screen.findByRole("searchbox", { name: "Find a metric" });
    fireEvent.change(search, { target: { value: "TEMP press" } });
    expect(screen.getByRole("button", { name: /^Motor temp/ })).toBeVisible();
    expect(screen.queryByRole("button", { name: /^Rpm/ })).not.toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Energy monitor" })).not.toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent("1 of 4 metrics");
    fireEvent.change(search, { target: { value: "motor_temp" } });
    expect(screen.getByRole("button", { name: /^Motor temp/ })).toBeVisible();
    fireEvent.change(search, { target: { value: "voltage" } });
    expect(screen.getByText(/No metric matches “voltage”/)).toBeInTheDocument();
  });

  it("opens a metric's chart, which stays open in another range", async () => {
    answer([stream()]);
    renderCharts();
    fireEvent.click(await screen.findByRole("button", { name: /^Soc/ }));
    // The newest value, not the average of the newest minute.
    await screen.findByRole("img", { name: "Soc over the last 24h: latest 87.4%, peak 88.0%" });
    expect(appApi.getDeviceAppTelemetry).toHaveBeenCalledTimes(1);
    expect(vi.mocked(appApi.getDeviceAppTelemetry).mock.calls[0][3]).toEqual({
      applicationId: "app-1",
      stream: "energy.metrics",
      fields: ["soc_percent"],
      range: "24h",
    });
    // An alert starts just above the highest value in the range.
    expect(screen.getByRole("link", { name: "Create alert" })).toHaveAttribute(
      "href",
      "/organizations/org/rules/new?app=app-1&stream=energy.metrics&c=soc_percent%3Agt%3A88&device=dev",
    );

    fireEvent.click(screen.getByRole("button", { name: "Refresh app data" }));
    await waitFor(() => expect(appApi.getDeviceAppTelemetry).toHaveBeenCalledTimes(2));

    fireEvent.click(screen.getByRole("radio", { name: "7d" }));
    await screen.findByRole("img", { name: /Soc over the last 7d/ });
    expect(appApi.getDeviceAppStreams).toHaveBeenLastCalledWith("t", "org", "dev", "7d");

    fireEvent.click(screen.getByRole("button", { name: /^Soc/, expanded: true }));
    expect(screen.queryByRole("img", { name: /Soc over/ })).not.toBeInTheDocument();
  });

  it("says how many metrics are left out, also of a search", async () => {
    answer([stream({ more_fields: 12 })]);
    renderCharts();
    expect(await screen.findByText(/12 more metrics not listed/)).toBeInTheDocument();
    fireEvent.change(screen.getByRole("searchbox"), { target: { value: "voltage" } });
    expect(screen.getByText(/12 metrics that were sent less recently/)).toBeInTheDocument();
  });

  it("tells metrics with the same label in one stream apart, and shows small values", async () => {
    answer([
      stream({
        metrics: [
          metric("energy_kw", { label: "Energy", unit: "kW" }),
          metric("energy_kwh", { label: "Energy", unit: "kWh" }),
          metric("leak_amps", { label: "Leak", unit: "A", value: 0.004 }),
        ],
      }),
    ]);
    renderCharts();
    expect(await screen.findByRole("button", { name: /^Energy · energy_kw 1 kW/ })).toBeVisible();
    expect(screen.getByRole("button", { name: /^Energy · energy_kwh/ })).toBeVisible();
    expect(screen.getByRole("button", { name: /^Leak 0\.004 A/ })).toBeVisible();
  });

  it("lists the fields of a control plane that does not name them yet", async () => {
    answer([stream({ metrics: undefined })]);
    renderCharts();
    expect(await screen.findByRole("button", { name: /^soc_percent —/ })).toBeVisible();
  });

  it("keeps the values but says so when a refresh fails", async () => {
    answer([stream()]);
    renderCharts();
    await screen.findByRole("button", { name: /^Soc/ });
    vi.mocked(appApi.getDeviceAppStreams).mockRejectedValue(new ApiError(502, "x", "No answer."));
    fireEvent.click(screen.getByRole("button", { name: "Refresh app data" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/may be old. No answer./);
    expect(screen.getByRole("button", { name: /^Soc/ })).toBeVisible();
  });

  it("shows nothing any more when the server now refuses", async () => {
    answer([stream()]);
    renderCharts();
    await screen.findByRole("button", { name: /^Soc/ });
    vi.mocked(appApi.getDeviceAppStreams).mockRejectedValue(new ApiError(403, "x", "No access."));
    fireEvent.click(screen.getByRole("button", { name: "Refresh app data" }));
    expect(await screen.findByText("No access.")).toBeInTheDocument();
    // It does not come back with the next failure either.
    vi.mocked(appApi.getDeviceAppStreams).mockRejectedValue(new ApiError(502, "x", "No answer."));
    fireEvent.click(screen.getByRole("button", { name: "Refresh app data" }));
    await waitFor(() => expect(appApi.getDeviceAppStreams).toHaveBeenCalledTimes(3));
    expect(screen.queryByRole("button", { name: /^Soc/ })).not.toBeInTheDocument();
  });

  it("says so when an empty list could not be refreshed", async () => {
    answer([]);
    renderCharts();
    await screen.findByText("No app data in this range.");
    vi.mocked(appApi.getDeviceAppStreams).mockRejectedValue(new ApiError(502, "x", "No answer."));
    fireEvent.click(screen.getByRole("button", { name: "Refresh app data" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/No answer./);
    expect(screen.getByText("No app data in this range.")).toBeInTheDocument();
  });

  it("takes the chart's newest value when the list is older, and no peak from after the end", async () => {
    const minute = (n: number) => new Date(Date.parse(start) + n * 60_000).toISOString();
    answer([
      stream({
        metrics: [
          metric("old", { label: "Old", value: 10, at: minute(0) }),
          metric("just", { label: "Just", value: 95, at: minute(60.5) }),
          metric("ahead", { label: "Ahead", value: 500, at: minute(65) }),
        ],
      }),
    ]);
    renderCharts();
    fireEvent.click(await screen.findByRole("button", { name: /^Old/ }));
    expect(await screen.findByRole("img", { name: /^Old .*latest 87.*, peak 88/ })).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: /^Just/ }));
    expect(await screen.findByRole("img", { name: /^Just .*latest 95.*, peak 95/ })).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: /^Ahead/ }));
    expect(
      await screen.findByRole("img", { name: /^Ahead .*latest 500.*, peak 88/ }),
    ).toBeVisible();
  });

  it("does not swap the stream of an open download form, and keeps an error through a search", async () => {
    answer([
      stream(),
      stream({ stream: "energy.alerts", fields: ["soc_percent"], metrics: [metrics[0]] }),
    ]);
    renderCharts();
    fireEvent.click(await screen.findByRole("button", { name: "Download CSV of Energy monitor" }));
    expect(screen.getByLabelText("Stream")).toHaveValue("energy.metrics");
    answer([stream({ stream: "energy.alerts", fields: ["soc_percent"], metrics: [metrics[0]] })]);
    fireEvent.click(screen.getByRole("button", { name: "Refresh app data" }));
    expect(
      await screen.findByText(/energy.metrics has no data in this range any more/),
    ).toBeVisible();
    expect(screen.getByRole("button", { name: "Download" })).toBeDisabled();
    fireEvent.change(screen.getByLabelText("Stream"), { target: { value: "energy.alerts" } });

    let refuse: (error: Error) => void = () => {};
    vi.mocked(appApi.downloadDeviceAppTelemetryCsv).mockReturnValueOnce(
      new Promise((_, reject) => (refuse = reject)),
    );
    fireEvent.click(screen.getByRole("button", { name: "Download" }));
    fireEvent.mouseDown(document.body);
    fireEvent.change(screen.getByRole("searchbox"), { target: { value: "voltage" } });
    expect(screen.queryByRole("region", { name: "Energy monitor" })).not.toBeInTheDocument();
    refuse(new ApiError(413, "too_many_rows", "Pick a shorter range."));
    fireEvent.change(screen.getByRole("searchbox"), { target: { value: "" } });
    expect(await screen.findByText("Pick a shorter range.")).toBeVisible();
  });

  it("explains an empty device", async () => {
    vi.mocked(appApi.getDeviceAppStreams).mockResolvedValue({
      device_id: "dev",
      range: "24h",
      since: start,
      streams: [],
      more_streams: 0,
    });
    renderCharts();
    expect(await screen.findByText("No app data in this range.")).toBeInTheDocument();
    expect(appApi.getDeviceAppTelemetry).not.toHaveBeenCalled();
  });

  it("shows why app data is unavailable", async () => {
    vi.mocked(appApi.getDeviceAppStreams).mockRejectedValue(
      new ApiError(501, "data_plane_not_supported", "App charts need the ClickHouse event store."),
    );
    renderCharts();
    expect(
      await screen.findByText("App charts need the ClickHouse event store."),
    ).toBeInTheDocument();
    cleanup();

    vi.mocked(appApi.getDeviceAppStreams).mockRejectedValue(
      new ApiError(503, "telemetry_unavailable", "x"),
    );
    renderCharts();
    expect(await screen.findByText(/not enabled on this installation/)).toBeInTheDocument();
  });
});

describe("fieldSpec", () => {
  const series = (lo: number, hi: number) => ({
    name: "f",
    points: [{ t: start, avg: (lo + hi) / 2, min: lo, max: hi, count: 1 }],
  });

  it("fits the axis to the data", () => {
    expect(fieldSpec("f", series(0, 1)).domain).toEqual([0, 1]);
    expect(fieldSpec("f", series(80, 92)).domain).toEqual([80, 95]);
    expect(fieldSpec("f", series(-3, 2)).domain).toEqual([-4, 2]);
    expect(fieldSpec("f", series(5, 5)).domain).toEqual([4, 6]);
    expect(fieldSpec("f", { name: "f", points: [] }).domain).toEqual([0, 1]);
  });

  it("picks digits by magnitude", () => {
    expect(fieldSpec("f", series(1000, 2000)).digits).toBe(0);
    expect(fieldSpec("f", series(10, 20)).digits).toBe(1);
    // Narrow ranges get enough decimals to tell values apart.
    expect(fieldSpec("f", series(0.001, 0.002)).digits).toBe(4);
    expect(fieldSpec("f", series(3.301, 3.305)).digits).toBe(3);
    expect(fieldSpec("f", series(1000.2, 1000.8)).digits).toBe(1);
  });

  it("labels the axis readably", () => {
    const narrow = fieldSpec("f", series(3.301, 3.305));
    const [lo, hi] = narrow.domain!;
    const labels = [hi, (lo + hi) / 2, lo].map((v) => formatAxisValue(v, narrow));
    expect(new Set(labels).size).toBe(3);
    const big = fieldSpec("f", series(1_000_000, 1_250_000));
    expect(formatAxisValue(big.domain![1], big).length).toBeLessThanOrEqual(5);
  });

  it("downloads the chosen metrics of a stream in the range on screen", async () => {
    const wide = Array.from({ length: 20 }, (_, i) => `f${i}`);
    vi.mocked(appApi.getDeviceAppStreams).mockResolvedValue({
      device_id: "dev",
      range: "24h",
      since: start,
      streams: [
        stream(),
        stream({ stream: "wide.metrics", fields: wide, metrics: wide.map((f) => metric(f)) }),
      ],
      more_streams: 0,
    });
    vi.mocked(appApi.downloadDeviceAppTelemetryCsv)
      .mockReset()
      .mockResolvedValueOnce({
        blob: new Blob(["time,soc_percent\n"]),
        fileName: "energy.metrics.csv",
      });
    const revokeObjectURL = vi.fn();
    Object.assign(URL, { createObjectURL: vi.fn(() => "blob:csv"), revokeObjectURL });
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    renderCharts();

    const trigger = await screen.findByRole("button", { name: "Download CSV of Energy monitor" });
    fireEvent.click(trigger);
    expect(screen.getByLabelText("Stream")).toHaveValue("wide.metrics"); // the one with the most
    fireEvent.change(screen.getByLabelText("Stream"), { target: { value: "energy.metrics" } });
    fireEvent.click(screen.getByRole("checkbox", { name: /Phases l1/ }));
    fireEvent.click(screen.getByRole("button", { name: "Download" }));
    await waitFor(() => expect(click).toHaveBeenCalledTimes(1));
    expect(appApi.downloadDeviceAppTelemetryCsv).toHaveBeenCalledWith("t", "org", "dev", {
      applicationId: "app-1",
      stream: "energy.metrics",
      fields: ["soc_percent"],
      range: "24h",
    });
    expect(revokeObjectURL).toHaveBeenCalledWith("blob:csv");
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());

    fireEvent.click(trigger);
    fireEvent.change(screen.getByLabelText("Stream"), { target: { value: "wide.metrics" } });
    // As many as fit in one file.
    expect(screen.getAllByRole("checkbox", { checked: true })).toHaveLength(16);
    fireEvent.click(screen.getByRole("checkbox", { name: "f19" }));
    expect(screen.getByRole("alert")).toHaveTextContent("One file holds at most 16 metrics.");
    expect(screen.getByRole("button", { name: "Download" })).toBeDisabled();
    fireEvent.click(screen.getByRole("checkbox", { name: "f19" }));

    // A refusal shows also when the form was closed meanwhile.
    vi.mocked(appApi.downloadDeviceAppTelemetryCsv).mockRejectedValueOnce(
      new ApiError(413, "too_many_rows", "Pick a shorter range."),
    );
    fireEvent.click(screen.getByRole("button", { name: "Download" }));
    fireEvent.mouseDown(document.body);
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(await screen.findByRole("alert")).toHaveTextContent("Pick a shorter range.");
    click.mockRestore();
  });

  it("downloads chosen dates and refuses a window it can't serve", async () => {
    vi.mocked(appApi.getDeviceAppStreams).mockResolvedValue({
      device_id: "dev",
      range: "24h",
      since: start,
      streams: [stream()],
      more_streams: 0,
    });
    vi.mocked(appApi.getDeviceAppTelemetry).mockRejectedValue(new ApiError(503, "x", "x"));
    vi.mocked(appApi.downloadDeviceAppTelemetryCsv)
      .mockReset()
      .mockRejectedValueOnce(new ApiError(413, "too_many_rows", "Pick a shorter range."))
      .mockResolvedValueOnce({ blob: new Blob(["time\n"]), fileName: "energy.metrics.csv" });
    Object.assign(URL, { createObjectURL: vi.fn(() => "blob:csv"), revokeObjectURL: vi.fn() });
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    renderCharts();

    const trigger = await screen.findByRole("button", { name: "Download CSV of Energy monitor" });
    fireEvent.click(trigger);
    const from = screen.getByLabelText<HTMLInputElement>("From");
    const to = screen.getByLabelText<HTMLInputElement>("To");
    // Starts from the charted range.
    expect(Date.parse(to.value) - Date.parse(from.value)).toBe(24 * 3_600_000);

    const save = screen.getByRole("button", { name: "Download" });
    fireEvent.change(from, { target: { value: "2026-10-01T00:00" } });
    fireEvent.change(to, { target: { value: "2026-11-30T00:00" } });
    expect(screen.getByRole("alert")).toHaveTextContent("One file covers at most 31 days.");
    expect(save).toBeDisabled();
    fireEvent.change(to, { target: { value: "2026-09-30T00:00" } });
    expect(screen.getByRole("alert")).toHaveTextContent("The end must be after the start.");
    fireEvent.change(to, { target: { value: "" } });
    expect(save).toBeDisabled();

    // A refusal keeps the dates on screen to correct.
    fireEvent.change(to, { target: { value: "2026-10-03T12:30" } });
    fireEvent.click(save);
    expect(await screen.findByText("Pick a shorter range.")).toBeInTheDocument();
    expect(from).toHaveValue("2026-10-01T00:00");

    fireEvent.click(await screen.findByRole("button", { name: "Download" }));
    await waitFor(() => expect(click).toHaveBeenCalledTimes(1));
    expect(appApi.downloadDeviceAppTelemetryCsv).toHaveBeenLastCalledWith("t", "org", "dev", {
      applicationId: "app-1",
      stream: "energy.metrics",
      fields: ["soc_percent", "phases.l1"],
      start: new Date("2026-10-01T00:00").toISOString(),
      end: new Date("2026-10-03T12:30").toISOString(),
    });
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());

    fireEvent.click(trigger);
    fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" });
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(trigger).toHaveFocus();
    click.mockRestore();
  });
});

describe("adding a chart to a dashboard", () => {
  const dashboard: dashboardsApi.Dashboard = {
    id: "dash-1",
    organization_id: "org",
    name: "Energy",
    panels: [],
    default_device_id: null,
    default_device_group_id: null,
    default_all_devices: false,
    version: 3,
    created_at: start,
    updated_at: start,
  };
  const soc = {
    source: "app",
    application_id: "app-1",
    stream: "energy.metrics",
    name: "soc_percent",
  };

  beforeEach(() => {
    vi.resetAllMocks();
    vi.mocked(appApi.getDeviceAppStreams).mockResolvedValue({
      device_id: "dev",
      range: "24h",
      since: start,
      streams: [stream()],
      more_streams: 0,
    });
    vi.mocked(appApi.getDeviceAppTelemetry).mockResolvedValue({
      device_id: "dev",
      application_id: "app-1",
      stream: "energy.metrics",
      range: "24h",
      start,
      end,
      bucket_seconds: 60,
      series: [],
    });
  });
  afterEach(cleanup);

  const add = async () => {
    fireEvent.click(await screen.findByRole("button", { name: /^Soc/ }));
    fireEvent.click(await screen.findByRole("button", { name: "Add to dashboard" }));
  };

  it("appends to an existing dashboard, also when someone saved in between", async () => {
    vi.mocked(dashboardsApi.listDashboards).mockResolvedValue([
      { id: "dash-1", name: "Energy", panel_count: 1, updated_at: start, updated_by_name: null },
      { id: "dash-2", name: "Full", panel_count: 30, updated_at: start, updated_by_name: null },
    ]);
    vi.mocked(dashboardsApi.getDashboard)
      .mockResolvedValueOnce(dashboard)
      .mockResolvedValueOnce({ ...dashboard, version: 4 });
    vi.mocked(dashboardsApi.updateDashboard)
      .mockRejectedValueOnce(new ApiError(409, "dashboard_changed", "changed"))
      .mockResolvedValueOnce(dashboard);
    renderCharts(true);
    await add();
    expect(await screen.findByRole("radio", { name: /Full/ })).toBeDisabled();
    fireEvent.click(screen.getByRole("radio", { name: /Energy/ }));
    fireEvent.click(screen.getByRole("button", { name: "Add" }));
    expect(await screen.findByRole("link", { name: "Open dashboard" })).toHaveAttribute(
      "href",
      "/organizations/org/dashboards/dash-1?device=dev",
    );
    expect(dashboardsApi.updateDashboard).toHaveBeenLastCalledWith(
      "t",
      "org",
      "dash-1",
      expect.objectContaining({
        version: 4,
        panels: [expect.objectContaining({ metrics: [soc], type: "line" })],
      }),
    );
  });

  it("stays open while it saves, and a second try after a lost answer adds no second panel", async () => {
    vi.mocked(dashboardsApi.listDashboards).mockResolvedValue([
      { id: "dash-1", name: "Energy", panel_count: 1, updated_at: start, updated_by_name: null },
    ]);
    let stored = dashboard;
    let lose: (error: Error) => void = () => {};
    vi.mocked(dashboardsApi.getDashboard).mockImplementation(async () => stored);
    vi.mocked(dashboardsApi.updateDashboard).mockImplementation((_token, _org, _id, body) => {
      stored = { ...stored, ...body, version: 4 };
      return new Promise((_, reject) => (lose = reject));
    });
    renderCharts(true);
    await add();
    fireEvent.click(await screen.findByRole("radio", { name: /Energy/ }));
    fireEvent.click(screen.getByRole("button", { name: "Add" }));
    await waitFor(() => expect(dashboardsApi.updateDashboard).toHaveBeenCalled());
    expect(screen.getByRole("button", { name: "Cancel" })).toBeDisabled();
    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    lose(new Error("connection lost"));
    expect(await screen.findByRole("alert")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Add" }));
    expect(await screen.findByRole("link", { name: "Open dashboard" })).toBeInTheDocument();
    expect(dashboardsApi.updateDashboard).toHaveBeenCalledTimes(1);
  });

  it("makes a new dashboard when there is none", async () => {
    vi.mocked(dashboardsApi.listDashboards).mockResolvedValue([]);
    vi.mocked(dashboardsApi.createDashboard).mockResolvedValue(dashboard);
    renderCharts(true);
    await add();
    fireEvent.change(await screen.findByLabelText("Name of the new dashboard"), {
      target: { value: "Energy" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Add" }));
    await screen.findByRole("link", { name: "Open dashboard" });
    expect(dashboardsApi.createDashboard).toHaveBeenCalledWith(
      "t",
      "org",
      expect.objectContaining({ name: "Energy", default_device_id: "dev" }),
    );
    expect(
      screen.getByRole("link", { name: "Create dashboard from this device", hidden: true }),
    ).toHaveAttribute("href", "/organizations/org/dashboards?new=1&device=dev");
  });

  it("is not offered without the permission", async () => {
    renderCharts();
    fireEvent.click(await screen.findByRole("button", { name: /^Soc/ }));
    await screen.findByRole("link", { name: "Create alert" });
    expect(screen.queryByRole("button", { name: "Add to dashboard" })).not.toBeInTheDocument();
    expect(screen.queryByRole("link", { name: /Create dashboard/ })).not.toBeInTheDocument();
  });
});
