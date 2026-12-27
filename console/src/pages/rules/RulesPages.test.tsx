import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { listMetrics as listCatalog } from "@/api/dashboards";
import * as api from "@/api/rules";
import { AlertsPage } from "@/pages/rules/AlertsPage";
import { ChannelsPage } from "@/pages/rules/ChannelsPage";
import { DeviceHealthPage } from "@/pages/rules/DeviceHealthPage";
import { RuleEditorPage } from "@/pages/rules/RuleEditorPage";
import { RulesPage } from "@/pages/rules/RulesPage";

vi.mock("@/auth/AuthContext", () => ({ useAuth: () => ({ token: "test-token" }) }));
vi.mock("@/context/OrganizationContext", () => ({
  useOrganizationContext: () => ({
    organizations: [{ id: "org-1", current_user_role: "developer" }],
  }),
}));
vi.mock("@/api/rules", () => ({
  listAlerts: vi.fn(),
  listSilences: vi.fn(async () => []),
  acknowledgeAlert: vi.fn(async () => ({})),
  createSilence: vi.fn(),
  deleteSilence: vi.fn(),
  listRules: vi.fn(),
  setRuleEnabled: vi.fn(async () => ({})),
  listIntegrations: vi.fn(async () => []),
  createIntegration: vi.fn(),
  updateIntegration: vi.fn(),
  deleteIntegration: vi.fn(),
  getRule: vi.fn(),
  getRuleStatus: vi.fn(),
  listRuleVersions: vi.fn(async () => []),
  validateRule: vi.fn(),
  previewDevices: vi.fn(),
  testRule: vi.fn(),
  createRule: vi.fn(),
  updateRule: vi.fn(),
  deleteRule: vi.fn(),
  listMetrics: vi.fn(),
  queryLiveDevices: vi.fn(),
  checkRule: vi.fn(),
  getAlertSummary: vi.fn(),
  getChannelCapabilities: vi.fn(),
  testIntegration: vi.fn(),
}));
vi.mock("@/api/dashboards", () => ({ listMetrics: vi.fn() }));
vi.mock("@/api/fleet/devices", () => ({
  listDevices: vi.fn(async () => ({ items: [{ id: "dev-2", name: "pump-2" }], total: 1 })),
  getDevice: vi.fn(async () => ({ id: "dev-2", name: "pump-2" })),
}));
vi.mock("@/api/fleet/deviceGroups", () => ({
  listDeviceGroups: vi.fn(async () => [{ id: "grp-1", name: "Stores" }]),
}));
vi.mock("@/api/fleet/deviceTypes", () => ({ listDeviceTypes: vi.fn(async () => []) }));
vi.mock("@/api/fleet/applications", () => ({
  listApplications: vi.fn(async () => [
    {
      id: "app-1",
      organization_id: "org-1",
      slug: "heating",
      name: "Heating",
      description: null,
      enabled: true,
      permissions: { publish: ["heating.metrics", "heating.*"] },
    },
  ]),
  publishedStreams: (app?: { permissions: { publish?: string[] } }) =>
    (app?.permissions.publish ?? []).filter((s) => !s.includes("*")),
}));

const metric = (field: string, label: string, devices = 2): api.Metric => ({
  field,
  label,
  unit: "%",
  group: "System",
  description: "",
  suggested_operator: "gt",
  suggested_value: 80,
  devices,
  min: 10,
  max: 95,
});
const mailChannel: api.Integration = {
  id: "int-1",
  organization_id: "org-1",
  kind: "email",
  name: "Ops mail",
  url: "",
  recipients: ["ops@example.com"],
  chat_id: null,
  enabled: true,
  has_secret: false,
  created_at: "2026-11-13T12:00:00Z",
  updated_at: "2026-11-13T12:00:00Z",
};
const liveDevice: api.LiveDevice = {
  id: "dev-1",
  name: "pump-1",
  device_group_id: null,
  device_type_id: null,
  online: true,
  metrics_at: "2026-11-13T12:00:00Z",
  fresh: true,
  metrics: { cpu_percent: 93.26 },
  alerts: [
    { id: "a", rule_id: "r", rule_name: "High CPU", severity: "critical", status: "firing" },
  ],
};

const over = (name: string, value: number): api.CheckedDevice => ({
  device_id: name,
  device_name: name,
  value,
});
const check = (condition: Partial<api.CheckedCondition> = {}): api.RuleCheck => ({
  devices_total: 12,
  devices_reporting: 12,
  conditions: [
    {
      label: "CPU usage",
      unit: "%",
      checked: true,
      lowest: over("pump-7", 10),
      highest: over("pump-1", 95),
      devices: 12,
      combined: null,
      adds_up: true,
      running_total: false,
      ...condition,
    },
  ],
  alerting: 2,
  devices: [over("pump-1", 95), over("pump-2", 85)],
});

const alert: api.Alert = {
  id: "alert-1",
  organization_id: "org-1",
  rule_id: "rule-1",
  rule_version: 2,
  rule_name: "High CPU",
  device_id: "dev-12345678",
  episode: 1,
  fingerprint: "",
  severity: "critical",
  status: "firing",
  silenced: false,
  fired_at: "2026-11-13T12:00:00Z",
  acknowledged_at: null,
  acknowledged_by_user_id: null,
  resolved_at: null,
  resolve_reason: null,
  trigger_event_id: "ev-1",
  trigger_values: { cpu_percent: 97.5 },
};

function renderAt(path: string, pattern: string, element: ReactNode) {
  return render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path={pattern} element={element} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(api.listMetrics).mockResolvedValue([
    metric("cpu_percent", "CPU usage"),
    metric("memory_percent", "Memory usage"),
    metric("app.web.cpu", "web: CPU", 0),
  ]);
  vi.mocked(api.queryLiveDevices).mockResolvedValue({
    total: 3,
    matching: 1,
    devices: [liveDevice],
  });
  vi.mocked(api.checkRule).mockResolvedValue(check());
  vi.mocked(listCatalog).mockResolvedValue({
    metrics: [
      {
        source: "app",
        application_id: "app-1",
        application_name: "Heating",
        stream: "heating.metrics",
        name: "energy_kwh",
        label: "Energy",
        unit: "kWh",
        devices: 3,
      } as never,
    ],
    more: 0,
  });
  vi.mocked(api.getAlertSummary).mockResolvedValue({
    firing: 4,
    acknowledged: 1,
    devices: 3,
    by_severity: { critical: 2 },
    by_rule: { "rule-1": 4 },
  });
  vi.mocked(api.getChannelCapabilities).mockResolvedValue({ engine: true, email: true });
  vi.mocked(api.listIntegrations).mockResolvedValue([mailChannel]);
  vi.mocked(api.listRules).mockResolvedValue([]);
});

describe("AlertsPage", () => {
  it("lists active alerts and acknowledges one", async () => {
    vi.mocked(api.listAlerts).mockResolvedValue([alert]);
    renderAt(
      "/organizations/org-1/alerts",
      "/organizations/:organizationId/alerts",
      <AlertsPage />,
    );
    await waitFor(() => expect(screen.getByText("High CPU")).toBeInTheDocument());
    expect(await screen.findByText("CPU usage 97.5%")).toBeInTheDocument();
    expect(api.listAlerts).toHaveBeenCalledWith("test-token", "org-1", { limit: 50, active: true });
    fireEvent.click(screen.getByRole("button", { name: "Acknowledge" }));
    await waitFor(() =>
      expect(api.acknowledgeAlert).toHaveBeenCalledWith("test-token", "org-1", "alert-1"),
    );
  });

  it("shows counts and filters by severity, metric and text", async () => {
    vi.mocked(api.listAlerts).mockResolvedValue([{ ...alert, device_name: "pump-1" }]);
    renderAt(
      "/organizations/org-1/alerts?rule_id=rule-1",
      "/organizations/:organizationId/alerts",
      <AlertsPage />,
    );
    expect(await screen.findByText("pump-1")).toBeInTheDocument();
    fireEvent.click(await screen.findByRole("button", { name: /Critical/ }));
    fireEvent.change(screen.getByLabelText("Metric"), { target: { value: "memory_percent" } });
    fireEvent.change(screen.getByLabelText("Search"), { target: { value: "pump" } });
    await waitFor(() =>
      expect(api.listAlerts).toHaveBeenLastCalledWith("test-token", "org-1", {
        limit: 50,
        active: true,
        severity: "critical",
        rule_id: "rule-1",
        metric: "memory_percent",
        search: "pump",
      }),
    );
    fireEvent.click(screen.getByRole("button", { name: "Silence 2 h" }));
    await waitFor(() =>
      expect(vi.mocked(api.createSilence).mock.calls[0][2]).toMatchObject({
        rule_id: "rule-1",
        device_id: "dev-12345678",
      }),
    );
  });
});

describe("DeviceHealthPage", () => {
  it("filters devices by readings and offers the filter as a rule", async () => {
    renderAt(
      "/organizations/org-1/device-health",
      "/organizations/:organizationId/device-health",
      <DeviceHealthPage />,
    );
    expect(await screen.findByText("pump-1")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "CPU or memory > 80%" }));
    await waitFor(() =>
      expect(vi.mocked(api.queryLiveDevices).mock.lastCall?.[2]).toMatchObject({
        match: "any",
        conditions: [
          { field: "cpu_percent", operator: "gt", value: 80 },
          { field: "memory_percent", operator: "gt", value: 80 },
        ],
      }),
    );
    expect(screen.getByText("93.3%")).toHaveClass("text-destructive");
    expect(await screen.findByRole("status")).toHaveTextContent("1 of 3 devices match");
    expect(screen.getByRole("link", { name: "Create rule from this filter" })).toHaveAttribute(
      "href",
      "/organizations/org-1/rules/new?c=cpu_percent%3Agt%3A80%3A&c=memory_percent%3Agt%3A80%3A&match=any",
    );
  });
});

describe("ChannelsPage", () => {
  const open = () =>
    renderAt(
      "/organizations/org-1/channels",
      "/organizations/:organizationId/channels",
      <ChannelsPage />,
    );

  it("adds a Telegram bot and email recipients", async () => {
    vi.mocked(api.createIntegration).mockResolvedValue(mailChannel);
    open();
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Ops" } });
    fireEvent.change(screen.getByLabelText("Recipients"), {
      target: { value: "a@example.com, b@example.com" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Add channel" }));
    await waitFor(() =>
      expect(api.createIntegration).toHaveBeenCalledWith("test-token", "org-1", {
        kind: "email",
        name: "Ops",
        recipients: ["a@example.com", "b@example.com"],
      }),
    );
    await waitFor(() => expect(screen.getByLabelText("Name")).toHaveValue(""));
    fireEvent.change(screen.getByLabelText("Kind"), { target: { value: "telegram" } });
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Bot" } });
    fireEvent.change(screen.getByLabelText("Bot token"), { target: { value: "1:abc" } });
    fireEvent.change(screen.getByLabelText("Chat ID"), { target: { value: "-100" } });
    fireEvent.click(screen.getByRole("button", { name: "Add channel" }));
    await waitFor(() =>
      expect(api.createIntegration).toHaveBeenLastCalledWith("test-token", "org-1", {
        kind: "telegram",
        name: "Bot",
        chat_id: "-100",
        secret: "1:abc",
      }),
    );
  });

  it("sends a test and shows why it failed; warns without a mail server", async () => {
    vi.mocked(api.getChannelCapabilities).mockResolvedValue({ engine: true, email: false });
    vi.mocked(api.testIntegration).mockResolvedValue({ delivered: false, error: "chat not found" });
    open();
    fireEvent.click(await screen.findByRole("button", { name: "Send test to Ops mail" }));
    expect(await screen.findByText("Not delivered: chat not found")).toBeInTheDocument();
    expect(await screen.findByText(/no mail server yet/)).toBeInTheDocument();
  });
});

describe("RulesPage", () => {
  it("lists rules and toggles one", async () => {
    vi.mocked(api.listRules).mockResolvedValue([
      {
        id: "rule-1",
        organization_id: "org-1",
        name: "High CPU",
        enabled: true,
        current_version: 3,
        scope_type: "device_type",
        severity: "warning",
        definition: {},
        created_by_user_id: null,
        created_at: "2026-11-13T12:00:00Z",
        updated_at: "2026-11-13T12:00:00Z",
      },
    ]);
    renderAt("/organizations/org-1/rules", "/organizations/:organizationId/rules", <RulesPage />);
    await waitFor(() => expect(screen.getByText("High CPU")).toBeInTheDocument());
    expect(await screen.findByRole("link", { name: "4" })).toBeInTheDocument();
    expect(screen.getByText("device type")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "New rule" })).toBeInTheDocument();
    fireEvent.click(screen.getByLabelText("Enable High CPU"));
    await waitFor(() =>
      expect(api.setRuleEnabled).toHaveBeenCalledWith("test-token", "org-1", "rule-1", false),
    );
  });
});

describe("RuleEditorPage", () => {
  const open = (query = "") =>
    renderAt(
      `/organizations/org-1/rules/new${query}`,
      "/organizations/:organizationId/rules/:ruleId",
      <RuleEditorPage />,
    );
  const editor = () => {
    open();
    fireEvent.click(screen.getByRole("radio", { name: "All devices" }));
  };

  it("shows validation problems from the server", async () => {
    vi.mocked(api.validateRule).mockResolvedValue({
      valid: false,
      problems: [{ path: "severity", message: "must be info, warning or critical" }],
      condition_hash: null,
    });
    editor();
    fireEvent.click(screen.getByRole("tab", { name: "JSON" }));
    fireEvent.click(screen.getByRole("button", { name: "Validate" }));
    await waitFor(() =>
      expect(screen.getByText("must be info, warning or critical")).toBeInTheDocument(),
    );
    const [, , definition] = vi.mocked(api.validateRule).mock.calls[0];
    expect(definition).toMatchObject({ schema_version: 1, name: "High CPU" });
  });

  it("shows warnings for streams the rule engine does not receive", async () => {
    vi.mocked(api.validateRule).mockResolvedValue({
      valid: true,
      problems: [],
      warnings: [
        { path: "source.streams[0]", message: "The rule engine does not receive this stream yet" },
      ],
      condition_hash: "abc",
    });
    editor();
    fireEvent.click(screen.getByRole("tab", { name: "JSON" }));
    fireEvent.click(screen.getByRole("button", { name: "Validate" }));
    const list = await screen.findByRole("list", { name: "Warnings" });
    expect(list).toHaveTextContent("source.streams[0]");
    expect(list).toHaveTextContent("does not receive this stream");
    expect(screen.getByText("The rule is valid.")).toBeInTheDocument();
    // An edit makes the last check stale.
    fireEvent.change(screen.getByLabelText("Rule definition (JSON)"), {
      target: { value: "{}" },
    });
    expect(screen.queryByRole("list", { name: "Warnings" })).not.toBeInTheDocument();
  });

  it("refuses invalid JSON before calling the server", async () => {
    editor();
    fireEvent.click(screen.getByRole("tab", { name: "JSON" }));
    fireEvent.change(screen.getByLabelText("Rule definition (JSON)"), {
      target: { value: "{nope" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Create rule" }));
    expect(await screen.findByText(/not valid JSON/)).toBeInTheDocument();
    expect(api.createRule).not.toHaveBeenCalled();
  });

  it("runs a test and shows the transitions", async () => {
    vi.mocked(api.testRule).mockResolvedValue({
      steps: [
        { at: "2026-11-13T12:00:00Z", phase: "pending", values: { cpu_percent: 95 } },
        {
          at: "2026-11-13T12:05:00Z",
          phase: "firing",
          timer: true,
          transitions: [{ transition: "firing", episode: 1 }],
        },
      ],
    });
    editor();
    fireEvent.click(screen.getByRole("button", { name: "Run test" }));
    await waitFor(() => expect(screen.getByText("pending")).toBeInTheDocument());
    expect(screen.getAllByText("firing").length).toBeGreaterThan(0);
    expect(vi.mocked(api.testRule).mock.calls[0][3]).toHaveLength(10);
  });

  it("builds a rule in the form, with metric search and channels", async () => {
    vi.mocked(api.createRule).mockResolvedValue({ id: "rule-9" } as api.Rule);
    editor();
    expect(await screen.findByTestId("live-matches")).toHaveTextContent(
      "2 of 12 devices would alert right now, if it lasts 5 minutes: pump-1, pump-2",
    );
    const picker = screen.getByRole("combobox", { name: "Condition 1 metric" });
    fireEvent.focus(picker);
    fireEvent.change(picker, { target: { value: "memory" } });
    expect(await screen.findAllByRole("option", { name: /usage/ })).toHaveLength(1);
    fireEvent.click(screen.getByRole("option", { name: /Memory usage/ }));
    fireEvent.change(screen.getByLabelText("Condition 1 value"), { target: { value: "85" } });
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Memory" } });
    fireEvent.click(screen.getByRole("radio", { name: "Device group" }));
    fireEvent.click(await screen.findByLabelText("Notify Ops mail"));
    fireEvent.click(screen.getByRole("button", { name: "Create rule" }));
    expect(await screen.findByText(/Choose a device group/)).toBeInTheDocument();
    expect(api.createRule).not.toHaveBeenCalled();
    await screen.findByRole("option", { name: "Stores" });
    fireEvent.change(screen.getByLabelText("Device group"), { target: { value: "grp-1" } });
    fireEvent.click(screen.getByLabelText("Switch the rule on as soon as it is created"));
    expect(screen.getByTestId("rule-summary")).toHaveTextContent(
      "When Memory usage is above 85%, for at least 5 minutes: open a warning alert and notify 1 channel.",
    );
    fireEvent.click(screen.getByRole("button", { name: "Create rule" }));
    await waitFor(() => expect(api.createRule).toHaveBeenCalled());
    expect(vi.mocked(api.createRule).mock.calls[0][2]).toEqual({
      schema_version: 1,
      name: "Memory",
      enabled: false,
      severity: "warning",
      scope: { type: "group", group_id: "grp-1" },
      condition: {
        type: "duration",
        duration: "5m",
        condition: { type: "comparison", field: "memory_percent", operator: "gt", value: 85 },
      },
      cooldown: "10m",
      actions: [
        { type: "alert" },
        { type: "notification", integration_id: "int-1", on: ["firing", "resolved"] },
      ],
    });
  });

  it("moves between form and JSON, and keeps rules the form cannot show in JSON", async () => {
    editor();
    fireEvent.click(screen.getByRole("tab", { name: "JSON" }));
    const box = screen.getByLabelText("Rule definition (JSON)") as HTMLTextAreaElement;
    const definition = JSON.parse(box.value);
    fireEvent.change(box, { target: { value: JSON.stringify({ ...definition, name: "Edited" }) } });
    fireEvent.click(screen.getByRole("tab", { name: "Form" }));
    expect(screen.getByLabelText("Name")).toHaveValue("Edited");
    fireEvent.click(screen.getByRole("tab", { name: "JSON" }));
    const nested = { ...definition, condition: { type: "not", condition: definition.condition } };
    fireEvent.change(screen.getByLabelText("Rule definition (JSON)"), {
      target: { value: JSON.stringify(nested) },
    });
    fireEvent.click(screen.getByRole("tab", { name: "Form" }));
    expect(await screen.findByText(/features the form does not have/)).toBeInTheDocument();
    expect(screen.getByLabelText("Rule definition (JSON)")).toHaveValue(JSON.stringify(nested));
  });

  it("asks for the devices first", async () => {
    vi.mocked(api.createRule).mockResolvedValue({ id: "rule-9" } as api.Rule);
    open();
    for (const option of screen.getAllByRole("radio")) expect(option).not.toBeChecked();
    fireEvent.click(screen.getByRole("button", { name: "Create rule" }));
    expect(await screen.findByText(/Choose which devices the rule watches/)).toBeInTheDocument();
    expect(api.checkRule).not.toHaveBeenCalled();
    expect(api.createRule).not.toHaveBeenCalled();
  });

  it("keeps the device a chart came from, and the person can widen it", async () => {
    open("?device=dev-2&app=app-1&stream=heating.metrics&c=energy_kwh:gt:70");
    expect(screen.getByRole("radio", { name: "Chosen devices" })).toBeChecked();
    await waitFor(() =>
      expect(vi.mocked(api.checkRule).mock.lastCall?.[2]).toMatchObject({
        scope: { type: "device", device_ids: ["dev-2"], application_id: "app-1" },
        streams: ["heating.metrics"],
      }),
    );
    fireEvent.click(screen.getByRole("radio", { name: "All devices" }));
    await waitFor(() =>
      expect(vi.mocked(api.checkRule).mock.lastCall?.[2]).toMatchObject({
        scope: { type: "organization", application_id: "app-1" },
      }),
    );
  });

  it("picks an app metric from the list and offers the rise of a running total", async () => {
    vi.mocked(api.createRule).mockResolvedValue({ id: "rule-9" } as api.Rule);
    vi.mocked(api.checkRule).mockResolvedValue(
      check({
        label: "Energy",
        unit: "kWh",
        running_total: true,
        highest: over("press-03", 68),
        lowest: over("press-01", 12),
      }),
    );
    editor();
    fireEvent.focus(screen.getByRole("combobox", { name: "Condition 1 metric" }));
    fireEvent.click(await screen.findByRole("option", { name: /Energy/ }));
    expect(screen.getByLabelText("Condition 1 value")).toHaveValue(null);
    fireEvent.change(screen.getByLabelText("Condition 1 value"), { target: { value: "70" } });
    expect(screen.getByLabelText("Name")).toHaveValue("Energy above 70 kWh · Heating");
    expect(await screen.findByText(/Highest now: press-03, 68 kWh/)).toBeInTheDocument();
    fireEvent.click(await screen.findByRole("button", { name: "Use the rise in 1 hour" }));
    fireEvent.change(screen.getByLabelText("Condition 1 value"), { target: { value: "5" } });
    fireEvent.click(screen.getByRole("button", { name: "Create rule" }));
    await waitFor(() => expect(api.createRule).toHaveBeenCalled());
    expect(vi.mocked(api.createRule).mock.calls[0][2]).toMatchObject({
      name: "Energy rises more than 5 kWh in 1 hour · Heating",
      scope: { type: "organization", application_id: "app-1" },
      source: { streams: ["heating.metrics"] },
    });
  });

  it("watches a whole group as one: one alert for its total", async () => {
    vi.mocked(api.createRule).mockResolvedValue({ id: "rule-9" } as api.Rule);
    vi.mocked(api.checkRule).mockResolvedValue({
      ...check({ label: "Active power", unit: "kW", combined: 183.4 }),
      alerting: 1,
      devices: [],
    });
    open("?all=1&app=app-1&stream=heating.metrics&c=active_power_kw:gt:150");
    fireEvent.click(screen.getByRole("radio", { name: "Their total" }));
    expect(await screen.findByText(/Total of 12 devices now: 183.4 kW/)).toBeInTheDocument();
    expect(screen.getByText(/One alert for all 12 devices together/)).toBeInTheDocument();
    expect(screen.getByTestId("live-matches")).toHaveTextContent("It would alert right now");
    await waitFor(() =>
      expect(screen.getByLabelText("Name")).toHaveValue(
        "Total active power of all devices above 150 kW · Heating",
      ),
    );
    expect(screen.queryByRole("option", { name: /Sends no data/ })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Create rule" }));
    await waitFor(() => expect(api.createRule).toHaveBeenCalled());
    expect(vi.mocked(api.createRule).mock.calls[0][2]).toMatchObject({
      scope: { type: "organization", application_id: "app-1", combine: "total" },
    });
  });

  it("offers no total of a level, such as a temperature", async () => {
    vi.mocked(api.checkRule).mockResolvedValue(
      check({ label: "Temperature", unit: "°C", adds_up: false }),
    );
    open("?all=1&c=temperature_c:gt:30:");
    expect(await screen.findByText(/adding up °C says nothing/)).toBeInTheDocument();
    expect(screen.getByRole("radio", { name: "Their total" })).toBeDisabled();
    expect(screen.getByRole("radio", { name: "Their average" })).toBeEnabled();
  });

  it("shows an alert of devices watched as one without a device link", async () => {
    vi.mocked(api.listAlerts).mockResolvedValue([
      { ...alert, device_id: null, device_name: "Hall A (total)" },
    ]);
    renderAt(
      "/organizations/org-1/alerts",
      "/organizations/:organizationId/alerts",
      <AlertsPage />,
    );
    expect(await screen.findByText("Hall A (total)")).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Hall A (total)" })).not.toBeInTheDocument();
  });

  it("names a rule after its conditions until the person names it", async () => {
    editor();
    await waitFor(() => expect(screen.getByLabelText("Name")).toHaveValue("High CPU"));
    fireEvent.click(screen.getByRole("button", { name: "Add another condition" }));
    await waitFor(() =>
      expect(screen.getByLabelText("Name")).toHaveValue(
        "CPU usage above 80% and Memory usage above 80%",
      ),
    );
    fireEvent.change(screen.getByLabelText("Match"), { target: { value: "any" } });
    expect(screen.getByLabelText("Name")).toHaveValue(
      "CPU usage above 80% or Memory usage above 80%",
    );
    fireEvent.click(screen.getByRole("button", { name: "Remove condition 2" }));
    expect(screen.getByLabelText("Name")).toHaveValue("CPU usage above 80%");
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Boiler room" } });
    fireEvent.click(screen.getByRole("tab", { name: "JSON" }));
    fireEvent.click(screen.getByRole("tab", { name: "Form" }));
    fireEvent.change(screen.getByLabelText("Condition 1 value"), { target: { value: "85" } });
    expect(screen.getByLabelText("Name")).toHaveValue("Boiler room");
  });

  it("does not pick what was found for earlier words", async () => {
    editor();
    const picker = screen.getByRole("combobox", { name: "Condition 1 metric" });
    fireEvent.focus(picker);
    await screen.findByRole("option", { name: /Energy/ });
    fireEvent.change(picker, { target: { value: "xyz_other" } });
    expect(screen.queryByRole("option", { name: /Energy/ })).not.toBeInTheDocument();
    fireEvent.keyDown(picker, { key: "Enter" });
    fireEvent.keyDown(picker, { key: "Escape" });
    expect(picker).toHaveValue("CPU usage");
  });

  it("starts from a device health filter", async () => {
    renderAt(
      "/organizations/org-1/rules/new?c=memory_percent:gt:80:",
      "/organizations/:organizationId/rules/:ruleId",
      <RuleEditorPage />,
    );
    expect(screen.getByLabelText("Name")).toHaveValue("memory_percent above 80");
  });

  it("starts from an app data chart and saves a rule for that app", async () => {
    vi.mocked(api.createRule).mockResolvedValue({ id: "rule-9", warnings: [] } as never);
    renderAt(
      "/organizations/org-1/rules/new?all=1&app=app-1&stream=heating.metrics&c=temperature_c:gt:31",
      "/organizations/:organizationId/rules/:ruleId",
      <RuleEditorPage />,
    );
    expect(screen.getByLabelText("Condition 1 metric")).toHaveValue("temperature_c");
    await waitFor(() =>
      expect(screen.getByLabelText("Condition 1 metric")).toHaveAccessibleDescription("Heating"),
    );
    expect(screen.getByLabelText("Name")).toHaveValue("CPU usage above 31% · Heating");
    fireEvent.click(screen.getByRole("button", { name: /^(Create|Save)/ }));
    await waitFor(() => expect(api.createRule).toHaveBeenCalled());
    const definition = vi.mocked(api.createRule).mock.calls[0][2] as api.RuleDefinition;
    expect(definition.scope).toEqual({ type: "organization", application_id: "app-1" });
    expect(definition.source).toEqual({ streams: ["heating.metrics"] });
  });

  it("groups metrics by the app that sent them, and a device reading drops the app", async () => {
    vi.mocked(api.createRule).mockResolvedValue({ id: "rule-9", warnings: [] } as never);
    open("?all=1&app=app-1&stream=heating.metrics&c=temperature_c:gt:31");
    const picker = screen.getByRole("combobox", { name: "Condition 1 metric" });
    fireEvent.focus(picker);
    await screen.findByRole("option", { name: /Energy/ });
    const list = screen.getByRole("listbox", { name: "Condition 1 metric options" });
    expect(list).toHaveTextContent(/Heating.*Energy.*Device.*CPU usage/);
    fireEvent.click(screen.getByRole("button", { name: "Apps" }));
    expect(list).not.toHaveTextContent("CPU usage");
    fireEvent.click(screen.getByRole("button", { name: "Device" }));
    expect(list).not.toHaveTextContent("Energy");
    fireEvent.click(screen.getByRole("option", { name: /CPU usage/ }));
    expect(picker).toHaveAccessibleDescription("Device");
    fireEvent.click(screen.getByRole("button", { name: "Create rule" }));
    await waitFor(() => expect(api.createRule).toHaveBeenCalled());
    const definition = vi.mocked(api.createRule).mock.calls[0][2] as api.RuleDefinition;
    expect(definition.scope).toEqual({ type: "organization" });
    expect(definition.source).toBeUndefined();
  });

  it("alerts when an app goes quiet, picked from the apps that sent something", async () => {
    vi.mocked(api.createRule).mockResolvedValue({ id: "rule-9", warnings: [] } as never);
    editor();
    fireEvent.change(screen.getByLabelText("Condition 1 reading"), {
      target: { value: "absence" },
    });
    const from = screen.getByRole("combobox", { name: "Condition 1 data from" });
    expect(from).toHaveValue("The device itself");
    fireEvent.focus(from);
    fireEvent.click(await screen.findByRole("option", { name: /Heating/ }));
    await waitFor(() => expect(from).toHaveValue("Heating · heating.metrics"));
    fireEvent.click(screen.getByRole("button", { name: "Create rule" }));
    await waitFor(() => expect(api.createRule).toHaveBeenCalled());
    expect(vi.mocked(api.createRule).mock.calls[0][2]).toMatchObject({
      scope: { type: "organization", application_id: "app-1" },
      source: { streams: ["heating.metrics"] },
      condition: { type: "duration", condition: { type: "absence", duration: "5m" } },
    });
  });

  it("offers the device as a source only while no other condition reads an app", async () => {
    open("?all=1&app=app-1&stream=heating.metrics&c=temperature_c:gt:31&c=energy_kwh:gt:70");
    fireEvent.change(screen.getByLabelText("Condition 2 reading"), {
      target: { value: "absence" },
    });
    fireEvent.focus(screen.getByRole("combobox", { name: "Condition 2 data from" }));
    expect(await screen.findByRole("option", { name: /Heating/ })).toBeInTheDocument();
    expect(screen.queryByRole("option", { name: "The device itself" })).not.toBeInTheDocument();
  });

  it("does not offer the metrics of the devices chosen before", async () => {
    open("?device=dev-2&c=cpu_percent:gt:80");
    const picker = screen.getByRole("combobox", { name: "Condition 1 metric" });
    fireEvent.focus(picker);
    await screen.findByRole("option", { name: /Energy/ });
    fireEvent.keyDown(picker, { key: "Escape" });
    vi.mocked(listCatalog).mockReturnValue(new Promise(() => {}));
    fireEvent.click(screen.getByRole("radio", { name: "All devices" }));
    fireEvent.focus(picker);
    expect(screen.queryByRole("option", { name: /Energy/ })).not.toBeInTheDocument();
  });

  it("drops the previewed devices when the definition changes", async () => {
    vi.mocked(api.previewDevices).mockResolvedValue({ total: 3000, devices: [] } as never);
    editor();
    fireEvent.click(screen.getByRole("tab", { name: "JSON" }));
    fireEvent.click(screen.getByRole("button", { name: "Preview devices" }));
    expect(await screen.findByText(/Applies to 3000 devices/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("tab", { name: "Form" }));
    expect(screen.queryByText(/Applies to 3000 devices/)).not.toBeInTheDocument();
  });

  it("offers a typed name last, and not while a filter hides something", async () => {
    editor();
    const picker = screen.getByRole("combobox", { name: "Condition 1 metric" });
    fireEvent.focus(picker);
    fireEvent.change(picker, { target: { value: "energy" } });
    await screen.findByRole("option", { name: /Not listed yet/ });
    const options = screen.getAllByRole("option", { name: /energy/i });
    expect(options.map((o) => o.textContent)).toEqual([
      "Energy kWhHeating",
      "Not listed yet? Use the name energy",
    ]);
    fireEvent.click(screen.getByRole("button", { name: "Device" }));
    expect(screen.queryByRole("option", { name: /Not listed yet/ })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "All" }));
    fireEvent.keyDown(picker, { key: "ArrowDown" });
    fireEvent.keyDown(picker, { key: "Enter" });
    expect(picker).toHaveValue("energy");
  });

  it("reads a typed name from the rule's app, also when the device has a metric of that name", async () => {
    open("?all=1&app=app-1&stream=heating.metrics&c=temperature_c:gt:31");
    const picker = screen.getByRole("combobox", { name: "Condition 1 metric" });
    fireEvent.focus(picker);
    fireEvent.change(picker, { target: { value: "cpu_percent" } });
    fireEvent.click(await screen.findByRole("option", { name: /cpu_percent of Heating/ }));
    await waitFor(() =>
      expect(vi.mocked(api.checkRule).mock.lastCall?.[2]).toMatchObject({
        scope: { type: "organization", application_id: "app-1" },
        streams: ["heating.metrics"],
        conditions: [{ field: "cpu_percent" }],
      }),
    );
  });

  it("keeps the unit of a value apart from that of a rate of the same metric", async () => {
    const [energy] = check({ label: "Energy", unit: "kWh" }).conditions;
    vi.mocked(api.checkRule).mockResolvedValue({
      ...check(),
      conditions: [energy, { ...energy, unit: "kWh/s" }],
    });
    open("?all=1&app=app-1&stream=heating.metrics&c=energy_kwh:gt:70&c=energy_kwh:gt:1");
    fireEvent.change(screen.getByLabelText("Condition 2 reading"), { target: { value: "rate" } });
    await waitFor(() =>
      expect(screen.getByRole("group", { name: "Condition 2" })).toHaveTextContent("kWh/s"),
    );
    expect(screen.getByRole("group", { name: "Condition 1" })).not.toHaveTextContent("kWh/s");
  });

  it("waits for app metrics before it lists any, and a filter out of sight hides nothing", async () => {
    editor();
    const picker = screen.getByRole("combobox", { name: "Condition 1 metric" });
    fireEvent.focus(picker);
    // Device readings wait for the app metrics that go above them.
    expect(screen.queryByRole("option", { name: /CPU usage/ })).not.toBeInTheDocument();
    await screen.findByRole("option", { name: /Energy/ });
    fireEvent.click(screen.getByRole("button", { name: "Device" }));
    fireEvent.keyDown(picker, { key: "Escape" });
    fireEvent.change(screen.getByLabelText("Condition 1 reading"), {
      target: { value: "absence" },
    });
    const from = screen.getByRole("combobox", { name: "Condition 1 data from" });
    fireEvent.focus(from);
    expect(await screen.findByRole("option", { name: /Heating/ })).toBeInTheDocument();
    fireEvent.change(from, { target: { value: "device itself" } });
    expect(await screen.findByRole("option", { name: "The device itself" })).toBeInTheDocument();
  });

  it("lists the metric that fits before the metrics of an app that fits, each with its app", async () => {
    const m = (app: string, name: string, label: string) =>
      ({
        source: "app",
        application_id: app,
        application_name: app,
        stream: `${app}.metrics`,
        name,
        label,
        unit: "",
        devices: 1,
      }) as never;
    vi.mocked(listCatalog).mockResolvedValue({
      metrics: [
        m("power-meter", "frequency", "Frequency"),
        m("power-meter", "power", "Power"),
        m("power-meter", "active_energy", "Active energy"),
        m("machine", "active_power", "Active power"),
      ],
      more: 0,
    });
    editor();
    const picker = screen.getByRole("combobox", { name: "Condition 1 metric" });
    fireEvent.focus(picker);
    fireEvent.change(picker, { target: { value: "power" } });
    await waitFor(() =>
      expect(
        screen.getAllByRole("option", { name: /machine|power-meter/ }).map((o) => o.textContent),
      ).toEqual([
        "Powerpower-meter",
        "Active powermachine",
        "Frequencypower-meter",
        "Active energypower-meter",
      ]),
    );
    // Every word counts: "active" starts one label, but only the other holds both words.
    fireEvent.change(picker, { target: { value: "active power" } });
    await waitFor(() =>
      expect(
        screen.getAllByRole("option", { name: /machine|power-meter/ }).map((o) => o.textContent),
      ).toEqual(["Active powermachine", "Active energypower-meter"]),
    );
  });

  it("says what a rule written for any app reads, and keeps it", async () => {
    const definition = {
      schema_version: 1,
      name: "Too hot",
      scope: { type: "organization" },
      source: { streams: ["heating.metrics"] },
      condition: { type: "comparison", field: "temp", operator: "gt", value: 80 },
    };
    vi.mocked(api.getRule).mockResolvedValue({
      id: "rule-1",
      name: "Too hot",
      current_version: 1,
      enabled: true,
      definition,
    } as unknown as api.Rule);
    vi.mocked(api.updateRule).mockResolvedValue({ id: "rule-1" } as api.Rule);
    renderAt(
      "/organizations/org-1/rules/rule-1",
      "/organizations/:organizationId/rules/:ruleId",
      <RuleEditorPage />,
    );
    expect(await screen.findByText(/This rule reads/)).toHaveTextContent(
      "This rule reads heating.metrics of any app. Pick a metric above to read one app only.",
    );
    fireEvent.click(screen.getByRole("button", { name: "Save new version" }));
    await waitFor(() => expect(api.updateRule).toHaveBeenCalled());
    expect(vi.mocked(api.updateRule).mock.calls[0][3]).toMatchObject({
      scope: definition.scope,
      source: definition.source,
    });
  });

  it("saving a rule that is switched off keeps it off", async () => {
    vi.mocked(api.getRule).mockResolvedValue({
      id: "rule-1",
      name: "High CPU",
      current_version: 1,
      enabled: false,
      definition: {
        schema_version: 1,
        name: "High CPU",
        scope: { type: "organization" },
        condition: { type: "comparison", field: "cpu_percent", operator: "gt", value: 80 },
      },
    } as unknown as api.Rule);
    vi.mocked(api.updateRule).mockResolvedValue({ id: "rule-1" } as api.Rule);
    renderAt(
      "/organizations/org-1/rules/rule-1",
      "/organizations/:organizationId/rules/:ruleId",
      <RuleEditorPage />,
    );
    await screen.findByRole("heading", { name: "High CPU" });
    fireEvent.click(await screen.findByRole("button", { name: "Save new version" }));
    await waitFor(() => expect(api.updateRule).toHaveBeenCalled());
    expect(vi.mocked(api.updateRule).mock.calls[0][3]).toMatchObject({ enabled: false });
  });

  it("offers no shared value for a rule that alerts per event", async () => {
    vi.mocked(api.getRule).mockResolvedValue({
      id: "rule-1",
      name: "High CPU",
      current_version: 1,
      enabled: true,
      definition: {
        schema_version: 1,
        name: "High CPU",
        scope: { type: "organization" },
        condition: { type: "comparison", field: "cpu_percent", operator: "gt", value: 80 },
        alerting: { mode: "per_event" },
      },
    } as unknown as api.Rule);
    renderAt(
      "/organizations/org-1/rules/rule-1",
      "/organizations/:organizationId/rules/:ruleId",
      <RuleEditorPage />,
    );
    expect(await screen.findByText(/alerts once per event/)).toBeInTheDocument();
    expect(screen.getByRole("radio", { name: "Their average" })).toBeDisabled();
  });

  it("creates a rule and opens it", async () => {
    vi.mocked(api.createRule).mockResolvedValue({ id: "rule-9" } as api.Rule);
    vi.mocked(api.getRule).mockResolvedValue({
      id: "rule-9",
      name: "High CPU",
      current_version: 1,
      enabled: true,
      definition: { schema_version: 1 },
    } as unknown as api.Rule);
    vi.mocked(api.getRuleStatus).mockResolvedValue({
      rule_id: "rule-9",
      current_version: 1,
      enabled: true,
      devices: [],
    });
    editor();
    fireEvent.click(screen.getByRole("button", { name: "Create rule" }));
    await waitFor(() => expect(api.getRule).toHaveBeenCalledWith("test-token", "org-1", "rule-9"));
    expect(await screen.findByRole("button", { name: "Save new version" })).toBeInTheDocument();
    expect(await screen.findByText(/No device has reported/)).toBeInTheDocument();
  });
});
