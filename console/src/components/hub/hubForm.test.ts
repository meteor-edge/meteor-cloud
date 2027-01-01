import { describe, expect, it } from "vitest";

import type { HubFormField } from "@/api/hub";
import { emptyRow, formPayload, initialValues, isVisible } from "@/components/hub/hubForm";

function field(overrides: Partial<HubFormField>): HubFormField {
  return {
    name: "x",
    label: "X",
    help: "",
    type: "string",
    required: false,
    default: null,
    pattern: null,
    min: null,
    max: null,
    max_length: 256,
    options: [],
    columns: [],
    max_rows: 100,
    show_if: {},
    ...overrides,
  };
}

const FORM: HubFormField[] = [
  field({ name: "host", label: "Host", required: true, pattern: "[a-z0-9.-]+" }),
  field({ name: "port", label: "Port", type: "integer", default: 502, min: 1, max: 65535 }),
  field({
    name: "mode",
    type: "select",
    options: [
      { value: "tcp", label: "" },
      { value: "rtu", label: "" },
    ],
  }),
  field({ name: "serial", label: "Serial port", required: true, show_if: { mode: "rtu" } }),
  field({ name: "secret", type: "password" }),
  field({
    name: "registers",
    label: "Values",
    type: "table",
    required: true,
    default: [{ tag: "temperature", address: 0 }],
    columns: [
      {
        name: "tag",
        key: null,
        label: "Name",
        type: "string",
        options: [],
        default: null,
        min: null,
        max: null,
      },
      {
        name: "address",
        key: null,
        label: "Address",
        type: "integer",
        options: [],
        default: null,
        min: 0,
        max: 65535,
      },
      {
        name: "divider",
        key: null,
        label: "Divide by",
        type: "number",
        options: [],
        default: 1,
        min: 0,
        max: null,
      },
    ],
  }),
];

describe("hub install form", () => {
  it("starts from the defaults", () => {
    const values = initialValues(FORM);
    expect(values).toMatchObject({ host: "", port: "502", mode: "tcp", secret: "" });
    expect(values.registers).toEqual([{ tag: "temperature", address: "0", divider: "1" }]);
  });

  it("sends numbers as numbers and leaves hidden and empty fields out", () => {
    const values = { ...initialValues(FORM), host: "plc.local" };
    expect(formPayload(FORM, values)).toEqual({
      values: {
        host: "plc.local",
        port: 502,
        mode: "tcp",
        registers: [{ tag: "temperature", address: 0, divider: 1 }],
      },
    });
  });

  it("names the first problem", () => {
    const values = initialValues(FORM);
    expect(formPayload(FORM, values)).toEqual({ problem: "Host: required." });
    expect(formPayload(FORM, { ...values, host: "plc", port: "70000" })).toEqual({
      problem: "Port: at most 65535.",
    });
    expect(formPayload(FORM, { ...values, host: "PLC 1" })).toEqual({
      problem: "Host: not a valid value.",
    });
    expect(
      formPayload(FORM, {
        ...values,
        host: "plc",
        registers: [{ tag: "t", address: "", divider: "" }],
      }),
    ).toEqual({
      problem: "Values, row 1: fill in Address.",
    });
    expect(formPayload(FORM, { ...values, host: "plc", registers: [] })).toEqual({
      problem: "Values: add at least one row.",
    });
  });

  it("shows a field only for its select value", () => {
    const serial = FORM[3];
    expect(isVisible(serial, { mode: "tcp" }, FORM)).toBe(false);
    expect(isVisible(serial, { mode: "rtu" }, FORM)).toBe(true);
    const values = { ...initialValues(FORM), host: "plc", mode: "rtu" };
    expect(formPayload(FORM, values)).toEqual({ problem: "Serial port: required." });
  });

  it("counts a hidden select as its default, like the server", () => {
    const options = (...values: string[]) => values.map((value) => ({ value, label: "" }));
    const form: HubFormField[] = [
      field({
        name: "transport",
        type: "select",
        default: "tcp",
        options: options("tcp", "serial"),
      }),
      field({
        name: "mode",
        type: "select",
        default: "ascii",
        show_if: { transport: "serial" },
        options: options("ascii", "rtu"),
      }),
      field({ name: "baud", required: true, show_if: { mode: "rtu" } }),
    ];
    expect(isVisible(form[2], { transport: "serial", mode: "rtu" }, form)).toBe(true);
    expect(isVisible(form[2], { transport: "tcp", mode: "rtu" }, form)).toBe(false);
  });

  it("resolves a select that stands before the one that shows it", () => {
    const options = (...values: string[]) => values.map((value) => ({ value, label: "" }));
    const select = (name: string, values: string[], show_if = {}) =>
      field({ name, type: "select", default: values[0], show_if, options: options(...values) });
    const form: HubFormField[] = [
      select("parity", ["none", "even"], { mode: "ascii" }),
      select("mode", ["ascii", "rtu"], { transport: "serial" }),
      select("transport", ["tcp", "serial"]),
      field({ name: "note", required: true, show_if: { parity: "even" } }),
    ];
    // transport hides mode, which counts as ascii, which shows parity.
    const values = { transport: "tcp", mode: "rtu", parity: "even", note: "" };
    expect(formPayload(form, values)).toEqual({ problem: "X: required." });
  });

  it("sends a choice exactly as the app names it, whatever the field is called", () => {
    const form: HubFormField[] = [
      field({
        name: "constructor",
        type: "select",
        default: "tcp",
        options: ["tcp", "rtu "].map((value) => ({ value, label: "" })),
      }),
      field({ name: "note", show_if: { constructor: "rtu " } }),
    ];
    const values = { constructor: "rtu ", note: "hi" };
    expect(formPayload(form, values)).toEqual({ values });
  });

  it("trims text like the server, and refuses a whole number it cannot send exactly", () => {
    const values = { ...initialValues(FORM), host: " plc.local " };
    expect(formPayload(FORM, values)).toMatchObject({ values: { host: "plc.local" } });
    const count = [field({ name: "count", type: "integer" })];
    expect(formPayload(count, { count: "9007199254740993" })).toEqual({
      problem: "X: enter a whole number.",
    });
  });

  it("starts a table select at its first option and skips patterns only Python reads", () => {
    const columns = [
      {
        name: "type",
        key: null,
        label: "Type",
        type: "select" as const,
        options: ["16int", "32float"],
        default: null,
        min: null,
        max: null,
      },
    ];
    expect(emptyRow(columns)).toEqual({ type: "16int" });
    const named = [field({ name: "host", pattern: "(?P<host>[a-z]+)" })];
    expect(formPayload(named, { host: "plc" })).toEqual({ values: { host: "plc" } });
  });

  it("starts from an installed app's settings, with passwords empty", () => {
    const values = initialValues(FORM, {
      host: "plc.local",
      mode: "rtu",
      secret: "never shown",
      registers: [{ tag: "pressure", address: 7 }],
    });
    expect(values.host).toBe("plc.local");
    expect(values.port).toBe("502");
    expect(values.mode).toBe("rtu");
    expect(values.secret).toBe("");
    expect(values.registers).toEqual([{ tag: "pressure", address: "7", divider: "1" }]);
  });

  it("lets a password the device has stay empty", () => {
    const form = [field({ name: "key", label: "Key", type: "password", required: true })];
    expect(formPayload(form, { key: "" })).toEqual({ problem: "Key: required." });
    expect(formPayload(form, { key: "" }, ["key"])).toEqual({ values: {} });
  });
});
