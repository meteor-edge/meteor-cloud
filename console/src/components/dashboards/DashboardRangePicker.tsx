import { useEffect, useId, useRef, useState, type FormEvent } from "react";
import { CalendarRange } from "lucide-react";

import type { DashboardRange } from "@/api/dashboards";
import { RangePicker } from "@/components/fleet/DeviceTelemetryCharts";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { addDays, formatDay, formatRange, oldestDay, toDay } from "@/lib/dashboardRange";
import { cn } from "@/lib/utils";

/** The usual ranges, and days of one's own as far back as data is kept. */
export function DashboardRangePicker({
  value,
  onChange,
  kept,
}: {
  value: DashboardRange;
  onChange: (range: DashboardRange) => void;
  /** How long the data is kept: days (null: forever), and in words. */
  kept: { days: number | null; text: string };
}) {
  const id = useId();
  const root = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const [open, setOpen] = useState(false);
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const custom = typeof value !== "string";
  const today = toDay(new Date());
  const oldest = oldestDay(kept.days);

  useEffect(() => {
    if (!open) return;
    const close = (event: MouseEvent) => {
      if (!root.current?.contains(event.target as Node)) setOpen(false);
    };
    document.addEventListener("mousedown", close);
    return () => document.removeEventListener("mousedown", close);
  }, [open]);

  function toggle() {
    if (!open) {
      const week = addDays(today, -6);
      setFrom(custom ? value.from : oldest && oldest > week ? oldest : week);
      setTo(custom ? value.to : today);
    }
    setOpen(!open);
  }

  function apply(range: DashboardRange) {
    onChange(range);
    setOpen(false);
    trigger.current?.focus();
  }

  const problem =
    !from || !to
      ? "Choose a first and a last day."
      : oldest && from < oldest
        ? `${kept.text} The first day can be ${formatDay(oldest)} or later.`
        : to > today
          ? "The last day can be today at the latest."
          : from > to
            ? "The last day is before the first."
            : null;

  function onSubmit(event: FormEvent) {
    event.preventDefault();
    if (!problem) apply({ from, to });
  }

  return (
    <div
      ref={root}
      className="relative flex flex-wrap items-center gap-2"
      onKeyDown={(event) => {
        if (event.key === "Escape" && open) {
          setOpen(false);
          trigger.current?.focus();
        }
      }}
    >
      <RangePicker value={custom ? null : value} onChange={onChange} longestDays={kept.days} />
      <button
        ref={trigger}
        type="button"
        aria-expanded={open}
        aria-haspopup="dialog"
        onClick={toggle}
        className={cn(
          "inline-flex h-8 items-center gap-1.5 rounded-md border px-2.5 text-xs font-medium tabular-nums transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
          custom
            ? "border-primary bg-primary text-primary-foreground"
            : "border-border bg-field text-muted-foreground hover:bg-[var(--tab-hover)] hover:text-foreground",
        )}
      >
        <CalendarRange className="h-3.5 w-3.5" aria-hidden />
        {custom ? formatRange(value) : "Custom"}
      </button>
      {open && (
        <form
          role="dialog"
          aria-label="Custom range"
          onSubmit={onSubmit}
          noValidate
          className="absolute left-0 top-full z-30 mt-2 w-80 max-w-[calc(100vw-2rem)] space-y-3 rounded-lg border border-border bg-[var(--dialog)] p-4 text-sm shadow-glow sm:left-auto sm:right-0"
        >
          <div className="grid grid-cols-2 gap-3">
            <div className="space-y-1.5">
              <Label htmlFor={`${id}-from`}>First day</Label>
              <Input
                id={`${id}-from`}
                type="date"
                autoFocus
                className="px-2"
                min={oldest ?? undefined}
                max={to && to < today ? to : today}
                value={from}
                onChange={(event) => setFrom(event.target.value)}
              />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor={`${id}-to`}>Last day</Label>
              <Input
                id={`${id}-to`}
                type="date"
                className="px-2"
                min={from || oldest || undefined}
                max={today}
                value={to}
                onChange={(event) => setTo(event.target.value)}
              />
            </div>
          </div>
          <p
            className={cn("text-xs", problem ? "text-destructive" : "text-muted-foreground")}
            role={problem ? "alert" : undefined}
          >
            {problem ?? kept.text}
          </p>
          <div className="flex items-center justify-between gap-2">
            {oldest ? (
              <Button
                type="button"
                size="sm"
                variant="ghost"
                onClick={() => apply({ from: oldest, to: today })}
              >
                All kept data
              </Button>
            ) : (
              <span />
            )}
            <Button type="submit" size="sm" disabled={Boolean(problem)}>
              Show
            </Button>
          </div>
        </form>
      )}
    </div>
  );
}
