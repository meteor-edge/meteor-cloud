import type { HubFormField, HubTableColumn } from "@/api/hub";
import {
  emptyRow,
  isVisible,
  type Cell,
  type FormValues,
  type Row,
} from "@/components/hub/hubForm";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

const selectClass = "h-10 w-full rounded-md border border-border bg-background px-3 text-sm";

function CellInput({
  id,
  column,
  value,
  onChange,
}: {
  id: string;
  column: HubTableColumn;
  value: Cell;
  onChange: (value: Cell) => void;
}) {
  const label = column.label || column.name;
  if (column.type === "boolean") {
    return (
      <input
        id={id}
        type="checkbox"
        aria-label={label}
        checked={value === true}
        onChange={(event) => onChange(event.target.checked)}
      />
    );
  }
  if (column.type === "select") {
    return (
      <select
        id={id}
        aria-label={label}
        className={selectClass}
        value={String(value)}
        onChange={(e) => onChange(e.target.value)}
      >
        {column.options.map((option) => (
          <option key={option} value={option}>
            {option}
          </option>
        ))}
      </select>
    );
  }
  return (
    <Input
      id={id}
      aria-label={label}
      inputMode={column.type === "string" ? undefined : "decimal"}
      value={String(value)}
      onChange={(event) => onChange(event.target.value)}
    />
  );
}

function TableField({
  field,
  rows,
  onChange,
}: {
  field: HubFormField;
  rows: Row[];
  onChange: (rows: Row[]) => void;
}) {
  function update(index: number, name: string, value: Cell) {
    onChange(rows.map((row, at) => (at === index ? { ...row, [name]: value } : row)));
  }
  return (
    <fieldset className="space-y-2">
      <legend className="text-sm font-medium">{field.label}</legend>
      {field.help && <p className="text-xs text-muted-foreground">{field.help}</p>}
      <div className="overflow-x-auto">
        <table className="w-full text-sm">
          <thead>
            <tr className="text-left text-xs text-muted-foreground">
              {field.columns.map((column) => (
                <th key={column.name} className="px-1 pb-1 font-medium">
                  {column.label || column.name}
                </th>
              ))}
              <th className="sr-only">Remove</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((row, index) => (
              <tr key={index}>
                {field.columns.map((column) => (
                  <td key={column.name} className="min-w-28 px-1 py-1">
                    <CellInput
                      id={`hub-${field.name}-${index}-${column.name}`}
                      column={column}
                      value={row[column.name] ?? ""}
                      onChange={(value) => update(index, column.name, value)}
                    />
                  </td>
                ))}
                <td className="px-1">
                  <Button
                    type="button"
                    variant="ghost"
                    size="sm"
                    aria-label={`Remove row ${index + 1}`}
                    onClick={() => onChange(rows.filter((_, at) => at !== index))}
                  >
                    ✕
                  </Button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <Button
        type="button"
        variant="secondary"
        size="sm"
        disabled={rows.length >= field.max_rows}
        onClick={() => onChange([...rows, emptyRow(field.columns)])}
      >
        Add a row
      </Button>
    </fieldset>
  );
}

/** The install form of a MeteorHub app, from its catalog fields. */
export function HubFormFields({
  form,
  values,
  onChange,
  kept = [],
}: {
  form: HubFormField[];
  values: FormValues;
  onChange: (values: FormValues) => void;
  /** Password fields the device already has: shown as unchanged when left empty. */
  kept?: string[];
}) {
  const set = (name: string, value: FormValues[string]) => onChange({ ...values, [name]: value });
  return (
    <div className="space-y-4">
      {form
        .filter((field) => isVisible(field, values, form))
        .map((field) => {
          const id = `hub-field-${field.name}`;
          if (field.type === "table") {
            return (
              <TableField
                key={field.name}
                field={field}
                rows={(values[field.name] as Row[]) ?? []}
                onChange={(rows) => set(field.name, rows)}
              />
            );
          }
          if (field.type === "boolean") {
            return (
              <div key={field.name} className="flex items-start gap-2">
                <input
                  id={id}
                  type="checkbox"
                  className="mt-1"
                  checked={values[field.name] === true}
                  onChange={(event) => set(field.name, event.target.checked)}
                />
                <div>
                  <Label htmlFor={id}>{field.label}</Label>
                  {field.help && <p className="text-xs text-muted-foreground">{field.help}</p>}
                </div>
              </div>
            );
          }
          return (
            <div key={field.name} className="space-y-1">
              <Label htmlFor={id}>
                {field.label}
                {field.required && <span aria-hidden="true"> *</span>}
              </Label>
              {field.type === "select" ? (
                <select
                  id={id}
                  className={selectClass}
                  value={String(values[field.name] ?? "")}
                  onChange={(event) => set(field.name, event.target.value)}
                >
                  {field.options.map((option) => (
                    <option key={option.value} value={option.value}>
                      {option.label || option.value}
                    </option>
                  ))}
                </select>
              ) : (
                <Input
                  id={id}
                  type={field.type === "password" ? "password" : "text"}
                  autoComplete={field.type === "password" ? "new-password" : "off"}
                  inputMode={
                    field.type === "integer" || field.type === "number" ? "decimal" : undefined
                  }
                  maxLength={field.max_length}
                  placeholder={
                    field.type === "password" && kept.includes(field.name)
                      ? "Unchanged (type to replace)"
                      : undefined
                  }
                  value={String(values[field.name] ?? "")}
                  onChange={(event) => set(field.name, event.target.value)}
                />
              )}
              {field.help && <p className="text-xs text-muted-foreground">{field.help}</p>}
            </div>
          );
        })}
    </div>
  );
}
