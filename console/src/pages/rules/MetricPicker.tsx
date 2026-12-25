import { useEffect, useId, useRef, useState } from "react";

import { useQuery } from "@tanstack/react-query";

import { listMetrics } from "@/api/dashboards";
import type { Metric } from "@/api/rules";
import { Input } from "@/components/ui/input";
import { cn } from "@/lib/utils";

import { formatNumber, useDebounced } from "./shared";

const FIELD = /^[A-Za-z0-9_-]+(\.[A-Za-z0-9_-]+)*$/;

/** A metric to pick: a device's own reading, or a number an app publishes. */
export type MetricOption = Metric & {
  app?: { application_id: string; stream: string; name: string };
};

/** Where app metrics are looked up, and what limits them. */
export type AppMetrics = {
  token: string;
  organizationId: string;
  deviceId?: string;
  groupId?: string;
  /** Only this app and these streams: the conditions of a rule read the same data. */
  only?: { application_id: string; streams: string[] };
};

/** What apps of the chosen devices report, searched on the server. */
function useAppMetrics(apps: AppMetrics | undefined, search: string, open: boolean) {
  const term = useDebounced(search.trim(), 250);
  const query = useQuery({
    queryKey: ["dashboard-metrics", "rules", apps, term],
    queryFn: () =>
      listMetrics(apps!.token, apps!.organizationId, {
        search: term,
        deviceId: apps!.deviceId,
        groupId: apps!.groupId,
        source: "app",
        applicationId: apps!.only?.application_id || undefined,
        limit: 200,
      }),
    enabled: Boolean(apps && open),
    placeholderData: (previous) => previous,
    retry: false,
  });
  const list: MetricOption[] = (query.data?.metrics ?? []).flatMap((m) =>
    m.source !== "app" || !m.application_id || (apps?.only && !apps.only.streams.includes(m.stream))
      ? []
      : [
          {
            field: m.name,
            label: m.label,
            unit: m.unit,
            group: m.application_name ?? "App",
            description: m.stream,
            suggested_operator: "",
            suggested_value: 0,
            devices: m.devices,
            min: null,
            max: null,
            app: {
              application_id: m.application_id,
              stream: m.stream,
              name: m.application_name ?? "App",
            },
          },
        ],
  );
  return {
    list,
    // Also while the list still answers the words typed before.
    loading:
      Boolean(apps && open) &&
      (query.isPlaceholderData || query.isLoading || term !== search.trim()),
    failed: query.isError,
    more: query.data?.more ?? 0,
  };
}

function range(metric: Metric, narrowed: boolean): string {
  // These numbers are of all devices, which says nothing about the chosen ones.
  if (narrowed) return "";
  if (metric.devices === 0) return "not reported yet";
  const devices = `${metric.devices} device${metric.devices === 1 ? "" : "s"}`;
  if (metric.min === null || metric.max === null) return devices;
  const low = formatNumber(metric.min, metric.unit);
  const high = formatNumber(metric.max, metric.unit);
  return `${devices} · now ${low === high ? low : `${low} – ${high}`}`;
}

/** Search box over every metric rules can use; any field name can also be typed. */
export function MetricPicker({
  metrics,
  apps,
  value,
  valueLabel,
  onChange,
  label,
  disabled,
}: {
  metrics: Metric[];
  /** Also offer what apps publish. */
  apps?: AppMetrics;
  value: string;
  /** The chosen metric's name, where metrics does not hold it. */
  valueLabel?: string;
  onChange: (field: string, metric?: MetricOption) => void;
  label: string;
  disabled?: boolean;
}) {
  const id = useId();
  const root = useRef<HTMLDivElement>(null);
  const [open, setOpen] = useState(false);
  const [search, setSearch] = useState("");
  const [cursor, setCursor] = useState(0);
  const shown = valueLabel ?? metrics.find((m) => m.field === value)?.label ?? value;

  useEffect(() => {
    if (!open) return;
    const close = (event: MouseEvent) => {
      if (!root.current?.contains(event.target as Node)) setOpen(false);
    };
    document.addEventListener("mousedown", close);
    return () => document.removeEventListener("mousedown", close);
  }, [open]);

  const words = search.toLowerCase().split(/\s+/).filter(Boolean);
  const appMetrics = useAppMetrics(apps, search, open);
  const own: MetricOption[] = metrics
    .filter((m) => {
      const text = `${m.field} ${m.label} ${m.group} ${m.description}`.toLowerCase();
      return words.every((w) => text.includes(w));
    })
    // Metrics devices report come first.
    .sort((a, b) => Number(b.devices > 0) - Number(a.devices > 0));
  // App metrics go before readings that no device sends.
  const reported = own.filter((m) => m.devices > 0);
  const found = [
    ...reported,
    ...(appMetrics.loading ? [] : appMetrics.list),
    ...own.filter((m) => m.devices === 0),
  ].slice(0, 200);
  const custom = search.trim();
  const offerCustom =
    FIELD.test(custom) && !appMetrics.loading && !found.some((m) => m.field === custom);

  const choose = (field: string, metric?: MetricOption) => {
    onChange(field, metric);
    setOpen(false);
    setSearch("");
  };

  return (
    <div className="relative" ref={root}>
      <Input
        role="combobox"
        aria-label={label}
        aria-expanded={open}
        aria-controls={`${id}-list`}
        aria-autocomplete="list"
        aria-activedescendant={open && found[cursor] ? `${id}-${cursor}` : undefined}
        disabled={disabled}
        placeholder={
          metrics.length || apps ? "Search metrics…" : "Type a field, e.g. temperature_c"
        }
        value={open ? search : shown}
        onFocus={() => {
          setOpen(true);
          setSearch("");
          setCursor(0);
        }}
        onBlur={(event) => {
          if (!root.current?.contains(event.relatedTarget as Node)) setOpen(false);
        }}
        onChange={(event) => {
          setSearch(event.target.value);
          setOpen(true);
          setCursor(0);
        }}
        onKeyDown={(event) => {
          if (event.key === "Escape") setOpen(false);
          if (event.key === "ArrowDown") {
            event.preventDefault();
            setOpen(true);
            setCursor((c) => Math.min(c + 1, found.length - 1));
          }
          if (event.key === "ArrowUp") {
            event.preventDefault();
            setCursor((c) => Math.max(c - 1, 0));
          }
          if (event.key === "Enter" && open) {
            event.preventDefault();
            if (found[cursor]) choose(found[cursor].field, found[cursor]);
            else if (offerCustom) choose(custom);
          }
        }}
      />
      {open && (
        <ul
          id={`${id}-list`}
          role="listbox"
          aria-label={`${label} options`}
          className="absolute z-30 mt-1 max-h-72 w-full min-w-80 overflow-y-auto rounded-md border border-border bg-background shadow-lg"
        >
          {found.map((metric, index) => (
            <li
              key={metric.app ? Object.values(metric.app).join(" ") + metric.field : metric.field}
              id={`${id}-${index}`}
              role="option"
              aria-selected={metric.field === value}
              className={cn(
                "cursor-pointer px-3 py-2 text-sm",
                index === cursor ? "bg-secondary" : "hover:bg-secondary",
                metric.devices === 0 && "text-muted-foreground",
              )}
              onMouseDown={(event) => event.preventDefault()}
              onClick={() => choose(metric.field, metric)}
            >
              <div className="flex justify-between gap-2">
                <span className="font-medium">{metric.label}</span>
                <span className="text-xs text-muted-foreground">{metric.group}</span>
              </div>
              <div className="flex flex-wrap justify-between gap-x-2 text-xs text-muted-foreground">
                <code className="min-w-0 truncate">
                  {metric.app ? `${metric.app.stream} · ${metric.field}` : metric.field}
                </code>
                <span>{range(metric, Boolean(apps?.deviceId || apps?.groupId))}</span>
              </div>
            </li>
          ))}
          {offerCustom && (
            <li
              role="option"
              aria-selected={false}
              className="cursor-pointer px-3 py-2 text-sm hover:bg-secondary"
              onMouseDown={(event) => event.preventDefault()}
              onClick={() => choose(custom)}
            >
              Use field <code>{custom}</code>
            </li>
          )}
          {appMetrics.loading && (
            <li className="px-3 py-2 text-sm text-muted-foreground">Loading app metrics…</li>
          )}
          {!appMetrics.loading && appMetrics.more > 0 && (
            <li className="px-3 py-2 text-xs text-muted-foreground">
              {appMetrics.more} more app metrics. Search to find them.
            </li>
          )}
          {appMetrics.failed && (
            <li className="px-3 py-2 text-sm text-destructive">Could not load app metrics.</li>
          )}
          {found.length === 0 && !offerCustom && !appMetrics.loading && (
            <li className="px-3 py-2 text-sm text-muted-foreground">No metric matches.</li>
          )}
        </ul>
      )}
    </div>
  );
}
