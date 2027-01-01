import type { HubFormField, HubTableColumn } from "@/api/hub";

/** What the inputs hold: text for every input, booleans for checkboxes, rows for tables. */
export type Cell = string | boolean;
export type Row = Record<string, Cell>;
export type FormValue = Cell | Row[];
export type FormValues = Record<string, FormValue>;

function initial(type: string, value: unknown, options: string[] = []): Cell {
  if (type === "boolean") return value === true;
  // A select shows its first option; hold that value, not an empty one.
  if (type === "select" && (value === null || value === undefined)) return options[0] ?? "";
  return value === null || value === undefined ? "" : String(value);
}

export function emptyRow(columns: HubTableColumn[]): Row {
  return Object.fromEntries(
    columns.map((column) => [column.name, initial(column.type, column.default, column.options)]),
  );
}

/**
 * The form's inputs: from ``given`` (an installed app's settings) where it has a value, else
 * from the catalog defaults. Passwords always start empty.
 */
export function initialValues(
  form: HubFormField[],
  given: Record<string, unknown> = {},
): FormValues {
  const values: FormValues = {};
  for (const field of form) {
    const value =
      field.type !== "password" && field.name in given ? given[field.name] : field.default;
    if (field.type === "table") {
      const rows = Array.isArray(value) ? (value as Record<string, unknown>[]) : [];
      values[field.name] = rows.map((row) => ({
        ...emptyRow(field.columns),
        ...Object.fromEntries(
          field.columns
            .filter((column) => column.name in row)
            .map((column) => [column.name, initial(column.type, row[column.name], column.options)]),
        ),
      }));
    } else if (field.type === "select" && value == null) {
      values[field.name] = field.options[0]?.value ?? "";
    } else if (field.type === "password") {
      values[field.name] = "";
    } else {
      values[field.name] = initial(field.type, value);
    }
  }
  return values;
}

/**
 * The value of every select as the server sees it (app/hub/render.py selected): a hidden select
 * is not sent, so it counts as its default. A select may stand before the one that shows it, so
 * each is resolved after those.
 */
function selects(form: HubFormField[], values: FormValues): Record<string, unknown> {
  const chosen: Record<string, unknown> = {};
  const fields = new Map(form.filter((f) => f.type === "select").map((f) => [f.name, f]));
  const resolve = (field: HubFormField) => {
    if (Object.hasOwn(chosen, field.name)) return;
    chosen[field.name] = field.default; // also ends a circle of show_if, which the catalog refuses
    for (const name of Object.keys(field.show_if)) {
      const other = fields.get(name);
      if (other) resolve(other);
    }
    const shown = Object.entries(field.show_if).every(([name, wanted]) => chosen[name] === wanted);
    if (shown) chosen[field.name] = values[field.name] || field.default;
  };
  fields.forEach(resolve);
  return chosen;
}

/** Whether a field applies, given the chosen select values (the server's rule). */
export function isVisible(field: HubFormField, values: FormValues, form: HubFormField[]): boolean {
  const chosen = selects(form, values);
  return Object.entries(field.show_if).every(([name, wanted]) => chosen[name] === wanted);
}

function matches(pattern: string, text: string): boolean {
  try {
    return new RegExp(`^(?:${pattern})$`).test(text);
  } catch {
    // A pattern only Python understands: the server checks it.
    return true;
  }
}

function number(
  label: string,
  text: string,
  integer: boolean,
  min: number | null,
  max: number | null,
): number | string {
  const value = Number(text);
  if (text.trim() === "" || !Number.isFinite(value)) return `${label}: enter a number.`;
  // Not "safe": too big to send exactly as typed.
  if (integer && !Number.isSafeInteger(value)) return `${label}: enter a whole number.`;
  if (min !== null && value < min) return `${label}: at least ${min}.`;
  if (max !== null && value > max) return `${label}: at most ${max}.`;
  return value;
}

function cell(label: string, column: HubTableColumn, raw: Cell): unknown {
  if (column.type === "boolean") return raw === true;
  if (column.type === "integer" || column.type === "number") {
    return number(label, String(raw), column.type === "integer", column.min, column.max);
  }
  return String(raw);
}

/**
 * The values to send (numbers as numbers, hidden and empty optional fields left out), or the
 * first problem in words. The server checks everything again; this only saves a round trip.
 */
export function formPayload(
  form: HubFormField[],
  values: FormValues,
  /** Password fields the device already has: left empty, the server keeps them. */
  kept: string[] = [],
): { values: Record<string, unknown> } | { problem: string } {
  const out: Record<string, unknown> = {};
  for (const field of form) {
    if (!isVisible(field, values, form)) continue;
    const raw = values[field.name];
    const label = field.label || field.name;
    if (field.type === "table") {
      const rows: Record<string, unknown>[] = [];
      for (const [index, row] of ((raw as Row[]) ?? []).entries()) {
        const cleaned: Record<string, unknown> = {};
        for (const column of field.columns) {
          const value = row[column.name];
          if (column.type !== "boolean" && String(value ?? "").trim() === "") {
            if (column.default === null || column.default === undefined) {
              return {
                problem: `${label}, row ${index + 1}: fill in ${column.label || column.name}.`,
              };
            }
            continue;
          }
          const result = cell(
            `${label}, row ${index + 1}, ${column.label || column.name}`,
            column,
            value,
          );
          if (typeof result === "string" && column.type !== "string" && column.type !== "select") {
            return { problem: result };
          }
          cleaned[column.name] = result;
        }
        rows.push(cleaned);
      }
      if (field.required && rows.length === 0)
        return { problem: `${label}: add at least one row.` };
      if (rows.length > field.max_rows)
        return { problem: `${label}: at most ${field.max_rows} rows.` };
      out[field.name] = rows;
      continue;
    }
    if (field.type === "boolean") {
      out[field.name] = raw === true;
      continue;
    }
    const typed = String(raw ?? "");
    const text = field.type === "select" ? typed : typed.trim(); // the server trims too
    if (text === "") {
      if (field.required && field.default == null && !kept.includes(field.name)) {
        return { problem: `${label}: required.` };
      }
      continue;
    }
    if (field.type === "integer" || field.type === "number") {
      const value = number(label, text, field.type === "integer", field.min, field.max);
      if (typeof value === "string") return { problem: value };
      out[field.name] = value;
      continue;
    }
    if (text.length > field.max_length)
      return { problem: `${label}: at most ${field.max_length} characters.` };
    if (field.pattern && field.type !== "password" && !matches(field.pattern, text)) {
      return { problem: `${label}: not a valid value.` };
    }
    out[field.name] = text;
  }
  return { values: out };
}
