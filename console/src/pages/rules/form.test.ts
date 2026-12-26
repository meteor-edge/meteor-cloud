import { describe, expect, it } from "vitest";

import {
  checkRequest,
  suggestedName,
  durationText,
  emptyForm,
  formProblems,
  fromDefinition,
  newCondition,
  sampleEvents,
  summary,
  TEMPLATES,
  toDefinition,
  type FormCondition,
} from "./form";

// A glob, so the console still type-checks where only its own folder exists (image build).
const examples = Object.values(
  import.meta.glob<Record<string, unknown>[]>("../../../../contracts/rules-v1.examples.json", {
    eager: true,
    import: "default",
  }),
).flat();

const full = {
  schema_version: 1,
  name: "Pressure",
  enabled: false,
  severity: "critical",
  scope: { type: "group", group_id: "g1", labels: { env: "prod" } },
  source: { streams: ["meteor.device.metrics"] },
  condition: {
    type: "duration",
    duration: "7m",
    condition: {
      type: "any",
      conditions: [
        { type: "comparison", field: "cpu_percent", operator: "between", min: 80, max: 100 },
        {
          type: "aggregate",
          function: "avg",
          field: "app.web.mem",
          window: "10m",
          operator: "gte",
          value: 5,
        },
        { type: "absence", duration: "5m" },
      ],
    },
  },
  cooldown: "1h30m",
  actions: [
    { type: "alert", severity: "info" },
    { type: "notification", integration_id: "i1", on: ["resolved", "firing"] },
    { type: "webhook", integration_id: "i2" },
    { type: "webhook", integration_id: "i3", params: { a: 1 } },
    { type: "command", command: "reboot" },
  ],
};

describe("rule form conversion", () => {
  it("keeps everything of a rule it can show", () => {
    const form = fromDefinition(full)!;
    expect(form.conditions.map((c) => c.kind)).toEqual(["value", "aggregate", "absence"]);
    expect(form.channels.map((c) => c.integration_id)).toEqual(["i1", "i2"]);
    const again = toDefinition(form);
    expect(again).toMatchObject({ enabled: false, cooldown: "1h30m", source: full.source });
    expect(again.scope).toEqual(full.scope);
    expect(again.condition).toEqual(full.condition);
    expect(again.actions).toContainEqual({
      type: "webhook",
      integration_id: "i3",
      params: { a: 1 },
    });
    expect(again.actions).toContainEqual({ type: "command", command: "reboot" });
    expect(fromDefinition(again)).toEqual(form);
  });

  it("refuses what it cannot show instead of dropping it", () => {
    const base = {
      ...full,
      condition: { type: "comparison", field: "a", operator: "gt", value: 1 },
    };
    expect(fromDefinition(base)).not.toBeNull();
    for (const change of [
      { condition: { type: "not", condition: base.condition } },
      { condition: { type: "comparison", field: "a", operator: "eq", value: "text" } },
      { condition: { type: "comparison", field: "a", operator: "eq", value: true } },
      { condition: { type: "comparison", field: "a", operator: "in", values: [1] } },
      { condition: { type: "all", conditions: [base.condition] } },
      { condition: { type: "absence", duration: "5m", streams: ["x"] } },
      { resolve: { type: "comparison", field: "other", operator: "lt", value: 1 } },
      { resolve: { type: "comparison", field: "a", operator: "lte", value: 1 } },
      { scope: null },
    ])
      expect(fromDefinition({ ...base, ...change }), JSON.stringify(change)).toBeNull();
  });

  it.each(examples.map((e) => [e.name, e] as [string, Record<string, unknown>]))(
    "contract example %s is shown losslessly or left to JSON",
    (_name, example) => {
      const form = fromDefinition(example);
      if (form) expect(fromDefinition(toDefinition(form))).toEqual(form);
    },
  );

  it("builds a resolve threshold on the healthy side", () => {
    const form = emptyForm({ resolveValue: "70" });
    expect(toDefinition(form).resolve).toEqual({
      type: "comparison",
      field: "cpu_percent",
      operator: "lt",
      value: 70,
    });
    expect(fromDefinition(toDefinition(form))).toEqual(form);
    expect(formProblems({ ...form, resolveValue: "85" })).toHaveLength(1);
    expect(
      toDefinition({ ...form, conditions: [newCondition(), newCondition()] }).resolve,
    ).toBeUndefined();
  });

  it("every template is complete and survives the JSON view", () => {
    for (const t of TEMPLATES) {
      const form = emptyForm(t.form);
      expect(formProblems(form)).toEqual([]);
      expect(fromDefinition(toDefinition(form))).toEqual(form);
    }
  });

  it("names what is missing", () => {
    expect(
      formProblems(
        emptyForm({
          name: " ",
          alert: null,
          scope: { type: "device", group_id: "", device_type_id: "", device_ids: [] },
          conditions: [
            newCondition({ field: "", value: "" }),
            newCondition({ operator: "between", value: "9", max: "1" }),
          ],
        }),
      ),
    ).toHaveLength(6);
  });

  it("says the rule in words and makes events that break it", () => {
    const form = emptyForm();
    expect(summary(form, {})).toBe(
      "When cpu_percent is above 80, for at least 5 minutes: open a warning alert.",
    );
    expect(durationText("90s")).toBe("90 seconds");
    const events = sampleEvents(form, Date.parse("2026-11-24T12:00:00Z"));
    expect(events.filter((e) => Number(e.data.cpu_percent) > 80)).toHaveLength(6);
    const span = Date.parse(events[6].time) - Date.parse(events[1].time);
    expect(span).toBeGreaterThan(5 * 60_000);
  });
});

describe("app data in the form", () => {
  const appForm = () =>
    emptyForm({
      name: "Heating too hot",
      scope: {
        type: "organization",
        group_id: "",
        device_type_id: "",
        device_ids: [],
        application_id: "app-1",
      },
      streams: ["heating.metrics"],
      conditions: [newCondition({ field: "temperature_c", value: "30" })],
    });

  it("writes the application and streams and reads them back", () => {
    const definition = toDefinition(appForm());
    expect(definition.scope).toEqual({ type: "organization", application_id: "app-1" });
    expect(definition.source).toEqual({ streams: ["heating.metrics"] });
    const back = fromDefinition(definition);
    expect(back?.scope.application_id).toBe("app-1");
    expect(back?.streams).toEqual(["heating.metrics"]);
    expect(back?.rest).toEqual({});
  });

  it("edits the streams of a source that has other keys and keeps those keys", () => {
    const definition = { ...toDefinition(emptyForm()), source: { streams: ["a.b"], other: 1 } };
    const form = fromDefinition(definition);
    expect(form?.streams).toEqual(["a.b"]);
    expect(form?.rest).toEqual({ source: { other: 1 } });
    expect(toDefinition(form!).source).toEqual({ streams: ["a.b"], other: 1 });
    expect(toDefinition({ ...form!, streams: ["c.d"] }).source).toEqual({
      streams: ["c.d"],
      other: 1,
    });
  });

  it("reopens an any-app rule as any app, so clearing the stream is refused", () => {
    const saved = toDefinition({
      ...appForm(),
      scope: { ...appForm().scope, application_id: "" },
    });
    expect(saved.scope).toEqual({ type: "organization" });
    const back = fromDefinition(saved)!;
    expect(back.scope.application_id).toBe("");
    expect(toDefinition(back)).toEqual(saved);
    expect(formProblems({ ...back, streams: [] })).toContain("Choose a metric that the app sends.");
  });

  it("refuses stream names the server would refuse", () => {
    const problems = formProblems({ ...appForm(), streams: ["Heating.metrics"] });
    expect(problems.some((p) => p.startsWith("Stream names are up to 8"))).toBe(true);
    expect(formProblems({ ...appForm(), streams: ["a.b.c.d.e.f.g.h.i"] }).length).toBe(1);
  });

  it("keeps devices watched as one through the definition, and says it in words", () => {
    const form = emptyForm({
      scope: { ...emptyForm().scope, type: "group", group_id: "g1", combine: "total" },
      conditions: [newCondition({ kind: "aggregate", field: "kw", value: "200", window: "15m" })],
      hold: "",
    });
    expect(toDefinition(form).scope).toEqual({ type: "group", group_id: "g1", combine: "total" });
    expect(fromDefinition(toDefinition(form))?.scope.combine).toBe("total");
    const kw = { kw: { label: "Active power", unit: "kW" } };
    expect(suggestedName(form, kw, "Hall A")).toBe(
      "Total active power of Hall A, average over 15 minutes, above 200 kW",
    );
    expect(formProblems(form)).toEqual([]);
    const refused = (over: Partial<FormCondition>) =>
      formProblems({ ...form, conditions: [newCondition(over)] }).length;
    expect(refused({ kind: "absence" })).toBe(1);
    expect(refused({ kind: "aggregate", fn: "count" })).toBe(1);
    expect(refused({ kind: "aggregate", fn: "delta" })).toBe(1);
    expect(refused({ kind: "aggregate", window: "30s" })).toBe(1);
  });

  it("gives each condition its own unit", () => {
    const form = emptyForm({
      conditions: [
        newCondition({ kind: "aggregate", fn: "rate", field: "energy", value: "1", window: "5m" }),
        newCondition({ kind: "aggregate", fn: "count", field: "energy", value: "9", window: "5m" }),
        newCondition({ field: "energy", value: "70" }),
      ],
    });
    const name = suggestedName(form, { energy: { label: "Energy", unit: "kWh" } });
    expect(name).toMatch(/above 1 kWh\/s and .* above 9 and Energy above 70 kWh$/);
  });
  it("names a rise in words and asks which devices when none are chosen", () => {
    const form = emptyForm({
      scope: { ...emptyForm().scope, type: "" },
      conditions: [
        newCondition({ kind: "aggregate", fn: "delta", field: "energy", value: "5", window: "1h" }),
      ],
    });
    expect(suggestedName(form, { energy: { label: "Energy", unit: "kWh" } })).toBe(
      "Energy rises more than 5 kWh in 1 hour",
    );
    expect(formProblems(form)).toContain("Choose which devices the rule watches.");
    expect(checkRequest(form)).toBeNull();
    expect(checkRequest({ ...form, scope: { ...form.scope, type: "organization" } })).toMatchObject(
      {
        scope: { type: "organization" },
        conditions: [{ kind: "aggregate", function: "delta", window: "1h", value: 5, max: null }],
      },
    );
  });

  it("asks for a stream and refuses device streams for one app", () => {
    expect(formProblems(appForm())).toEqual([]);
    expect(formProblems({ ...appForm(), streams: [] })).toContain(
      "Choose a metric that the app sends.",
    );
    // "Any app, by stream name" is an empty application id: it still needs a stream.
    const anyApp = { ...appForm(), streams: [] };
    anyApp.scope = { ...anyApp.scope, application_id: "" };
    expect(formProblems(anyApp)).toContain("Choose a metric that the app sends.");
    expect(formProblems({ ...appForm(), streams: ["meteor.device.metrics"] })).toContain(
      "A rule for one app reads only that app's streams, not meteor.* device streams.",
    );
    expect(formProblems({ ...appForm(), streams: ["bad stream"] })[0]).toMatch(/Stream names/);
  });

  it("says where data is missing for an app absence", () => {
    const form = { ...appForm(), conditions: [newCondition({ kind: "absence", window: "10m" })] };
    expect(summary(form, {})).toMatch(/^When no data arrives on heating.metrics for 10 minutes/);
  });
});
