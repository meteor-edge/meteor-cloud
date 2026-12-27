import type { ReactNode } from "react";
import { X } from "lucide-react";

import type { Metric } from "@/api/rules";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";

import {
  COMBINED_FUNCTIONS,
  conditionUnit,
  durationText,
  FUNCTIONS,
  OPERATORS,
  type FormCondition,
  type FormOperator,
} from "./form";
import { MetricPicker, type AppMetrics, type MetricOption, type ReadsApp } from "./MetricPicker";
import { DEVICE_ITSELF, selectClass } from "./shared";

const DURATIONS = ["30s", "1m", "2m", "5m", "10m", "15m", "30m", "1h", "2h", "6h", "12h", "24h"];

export function DurationSelect({
  id,
  label,
  value,
  onChange,
  none,
  disabled,
}: {
  id?: string;
  label: string;
  value: string;
  onChange: (value: string) => void;
  none?: string;
  disabled?: boolean;
}) {
  const options = value && !DURATIONS.includes(value) ? [...DURATIONS, value] : DURATIONS;
  return (
    <select
      id={id}
      aria-label={label}
      className={selectClass.replace("mt-1 ", "")}
      value={value}
      disabled={disabled}
      onChange={(event) => onChange(event.target.value)}
    >
      {none !== undefined && <option value="">{none}</option>}
      {options.map((d) => (
        <option key={d} value={d}>
          {durationText(d)}
        </option>
      ))}
    </select>
  );
}

const plain = selectClass.replace("mt-1 ", "");

/** One condition. Without kinds, only a current reading can be compared. */
export function ConditionRow({
  index,
  condition,
  metrics,
  apps,
  known,
  from,
  note,
  kinds = true,
  combined,
  disabled,
  children,
  onChange,
  onRemove,
}: {
  index: number;
  condition: FormCondition;
  metrics: Metric[];
  /** Also offer what apps publish. */
  apps?: AppMetrics;
  /** Name and unit of the chosen metric; an app's field can be named like a device reading. */
  known?: { label: string; unit: string };
  /** The app the data comes from, and the same with its stream; without it, the device itself. */
  from?: { app: string; full: string; reads: ReadsApp };
  /** Why the metric list may lack something. */
  note?: string;
  kinds?: boolean;
  /** The rule watches its devices as one: only what fits one shared value is offered. */
  combined?: boolean;
  disabled?: boolean;
  /** What the readings say about this condition now. */
  children?: ReactNode;
  /** metric is set when another one was picked from the list. */
  onChange: (condition: FormCondition, metric?: MetricOption) => void;
  onRemove?: () => void;
}) {
  const n = index + 1;
  const absence = condition.kind === "absence";
  const set = (over: Partial<FormCondition>) => onChange({ ...condition, ...over });
  const unit = conditionUnit(
    condition,
    (known ?? metrics.find((m) => m.field === condition.field))?.unit,
  );
  return (
    <div
      className="flex flex-wrap items-center gap-2 rounded-md border border-border p-3"
      role="group"
      aria-label={`Condition ${n}`}
    >
      <div className="w-full sm:w-72">
        <MetricPicker
          metrics={metrics}
          apps={apps}
          sources={absence}
          reads={from?.reads}
          note={note}
          source={kinds && !absence ? (from?.app ?? "Device") : undefined}
          sourceTitle={from?.full}
          valueLabel={absence ? (from?.full ?? DEVICE_ITSELF) : known?.label}
          label={absence ? `Condition ${n} data from` : `Condition ${n} metric`}
          value={condition.field}
          disabled={disabled}
          onChange={(field, metric) =>
            onChange(
              {
                ...condition,
                field,
                ...(metric?.app
                  ? { value: "", max: "" } // only the person knows a good limit
                  : metric
                    ? {
                        operator: metric.suggested_operator as FormOperator,
                        value: String(metric.suggested_value),
                        max: "",
                      }
                    : {}),
              },
              metric,
            )
          }
        />
      </div>
      {kinds && (
        <div className={absence ? "w-44" : "w-40"}>
          <select
            aria-label={`Condition ${n} reading`}
            className={plain}
            value={condition.kind === "aggregate" ? condition.fn : condition.kind}
            disabled={disabled}
            onChange={({ target: { value } }) =>
              set(
                value === "value" || value === "absence"
                  ? { kind: value }
                  : { kind: "aggregate", fn: value },
              )
            }
          >
            <option value="value">Current value</option>
            {FUNCTIONS.filter(
              (f) =>
                !combined ||
                COMBINED_FUNCTIONS.includes(f.id) ||
                (condition.kind === "aggregate" && f.id === condition.fn),
            ).map((f) => (
              <option key={f.id} value={f.id}>
                {f.label} over…
              </option>
            ))}
            {(!combined || absence) && <option value="absence">Sends no data for…</option>}
          </select>
        </div>
      )}
      {absence ? (
        <div className="w-36">
          <DurationSelect
            label={`Condition ${n} time without data`}
            value={condition.window}
            disabled={disabled}
            onChange={(window) => set({ window })}
          />
        </div>
      ) : (
        <>
          {condition.kind === "aggregate" && (
            <div className="w-36">
              <DurationSelect
                label={`Condition ${n} window`}
                value={condition.window}
                disabled={disabled}
                onChange={(window) => set({ window })}
              />
            </div>
          )}
          <div className={absence ? "w-44" : "w-40"}>
            <select
              aria-label={`Condition ${n} operator`}
              className={plain}
              value={condition.operator}
              disabled={disabled}
              onChange={(e) => set({ operator: e.target.value as FormOperator })}
            >
              {OPERATORS.map((o) => (
                <option key={o.id} value={o.id}>
                  {o.label}
                </option>
              ))}
            </select>
          </div>
          <div className="w-28">
            <Input
              aria-label={`Condition ${n} value`}
              type="number"
              step="any"
              value={condition.value}
              disabled={disabled}
              onChange={(e) => set({ value: e.target.value })}
            />
          </div>
          {condition.operator === "between" && (
            <>
              <span className="text-sm">and</span>
              <div className="w-28">
                <Input
                  aria-label={`Condition ${n} upper limit`}
                  type="number"
                  step="any"
                  value={condition.max}
                  disabled={disabled}
                  onChange={(e) => set({ max: e.target.value })}
                />
              </div>
            </>
          )}
          {unit && <span className="text-sm text-muted-foreground">{unit}</span>}
        </>
      )}
      {onRemove && !disabled && (
        <Button
          type="button"
          size="sm"
          variant="ghost"
          className="ml-auto px-2"
          aria-label={`Remove condition ${n}`}
          title="Remove"
          onClick={onRemove}
        >
          <X className="h-4 w-4" aria-hidden />
        </Button>
      )}
      {children && <div className="w-full">{children}</div>}
    </div>
  );
}
