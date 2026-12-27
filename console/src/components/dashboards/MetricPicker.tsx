import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Check, Search, X } from "lucide-react";

import { listMetrics, type MetricInfo, type MetricRef } from "@/api/dashboards";
import { ApiError } from "@/api/http";
import { Loading } from "@/components/ui/loading";
import { metricKey, metricRef } from "@/lib/dashboards";
import { cn } from "@/lib/utils";
import { useDebounced } from "@/pages/rules/shared";

/** Search and tick metrics that devices really report. Nobody types a name. */
export function MetricPicker({
  token,
  organizationId,
  value,
  onChange,
  max,
  deviceId,
  groupId,
}: {
  token: string;
  organizationId: string;
  value: MetricRef[];
  onChange: (metrics: MetricRef[]) => void;
  max: number;
  /** Only what this device reports. */
  deviceId?: string | null;
  /** Only what devices of this group report. */
  groupId?: string | null;
}) {
  const [search, setSearch] = useState("");
  const term = useDebounced(search.trim(), 250);
  const query = useQuery({
    queryKey: ["dashboard-metrics", organizationId, token, term, deviceId ?? null, groupId ?? null],
    queryFn: () => listMetrics(token, organizationId, { search: term, deviceId, groupId }),
    placeholderData: (previous) => previous,
    retry: (count, error) => !(error instanceof ApiError) && count < 1,
  });
  // Labels of chosen metrics, which a new search may hide from the list.
  const [labels, setLabels] = useState<Record<string, string>>({});
  const chosen = new Set(value.map(metricKey));
  const full = value.length >= max;
  const metrics = query.data?.metrics ?? [];
  const nameOf = (m: MetricRef) =>
    metrics.find((other) => metricKey(other) === metricKey(m))?.label ??
    labels[metricKey(m)] ??
    m.name;

  function toggle(metric: MetricRef & { label?: string }) {
    const key = metricKey(metric);
    if (chosen.has(key)) {
      onChange(value.filter((m) => metricKey(m) !== key));
    } else if (!full) {
      if (metric.label) setLabels((current) => ({ ...current, [key]: metric.label! }));
      onChange([...value, metricRef(metric)]);
    }
  }

  const detail = (m: MetricInfo) =>
    m.source === "device" ? "Device reading" : `${m.application_name} · ${m.stream}`;

  return (
    <div className="space-y-2">
      {value.length > 0 && (
        <div className="flex flex-wrap items-center gap-1.5" aria-label="Chosen metrics">
          {value.map((m) => (
            <span
              key={metricKey(m)}
              className="inline-flex max-w-[14rem] items-center gap-1 rounded-full border border-border bg-secondary py-0.5 pl-2.5 pr-1 text-xs"
            >
              <span className="truncate" title={nameOf(m)}>
                {nameOf(m)}
              </span>
              <button
                type="button"
                className="rounded-full p-0.5 text-muted-foreground hover:bg-background hover:text-foreground"
                aria-label={`Remove ${nameOf(m)}`}
                onClick={() => toggle(m)}
              >
                <X className="h-3 w-3" aria-hidden />
              </button>
            </span>
          ))}
          {full && <span className="text-xs text-muted-foreground">{max} at most</span>}
        </div>
      )}
      <div className="overflow-hidden rounded-md border border-border">
        <div className="relative border-b border-border bg-muted/30 p-2">
          <Search
            className="pointer-events-none absolute left-4 top-1/2 z-10 h-3.5 w-3.5 -translate-y-1/2 text-muted-foreground"
            aria-hidden
          />
          <input
            type="search"
            aria-label="Search metrics"
            placeholder="Search metrics or apps, for example temperature"
            value={search}
            onChange={(event) => setSearch(event.target.value)}
            className="h-8 w-full rounded-md border border-input bg-field pl-8 pr-2 text-sm placeholder:text-muted-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
          />
        </div>
        <ul
          role="listbox"
          aria-label="Metrics"
          aria-multiselectable
          className="max-h-56 overflow-y-auto"
        >
          {query.isLoading && (
            <li className="px-3 py-3">
              <Loading size="sm" label="Loading metrics…" />
            </li>
          )}
          {query.isError && (
            <li className="px-3 py-3 text-sm text-destructive">
              {query.error instanceof ApiError ? query.error.message : "Could not load metrics."}
            </li>
          )}
          {query.data && metrics.length === 0 && (
            <li className="px-3 py-3 text-sm text-muted-foreground">
              {term
                ? "No metric matches. Try another word."
                : "Nothing was reported in the last 30 days. Metrics appear here once a device sends data."}
            </li>
          )}
          {metrics.map((metric) => {
            const on = chosen.has(metricKey(metric));
            const blocked = full && !on;
            return (
              <li
                key={metricKey(metric)}
                role="option"
                aria-selected={on}
                aria-disabled={blocked}
                aria-label={`${metric.label}, ${detail(metric)}`}
                title={blocked ? `${max} metrics at most. Remove one first.` : undefined}
                tabIndex={0}
                onClick={() => toggle(metric)}
                onKeyDown={(event) => {
                  if (event.key === " " || event.key === "Enter") {
                    event.preventDefault();
                    toggle(metric);
                  }
                }}
                className={cn(
                  "flex cursor-pointer items-center gap-3 px-3 py-1.5 text-sm outline-none hover:bg-secondary focus-visible:bg-secondary",
                  on && "bg-primary/10",
                  blocked && "cursor-not-allowed opacity-50",
                )}
              >
                <span
                  aria-hidden
                  className={cn(
                    "flex h-4 w-4 shrink-0 items-center justify-center rounded border",
                    on ? "border-primary bg-primary text-primary-foreground" : "border-input",
                  )}
                >
                  {on && <Check className="h-3 w-3" />}
                </span>
                <span className="min-w-0 flex-1">
                  <span className="block truncate font-medium" title={metric.name}>
                    {metric.label}
                    {metric.unit && (
                      <span className="font-normal text-muted-foreground"> {metric.unit}</span>
                    )}
                  </span>
                  <span
                    className="block truncate text-xs text-muted-foreground"
                    title={detail(metric)}
                  >
                    {detail(metric)}
                  </span>
                </span>
                {!deviceId && (
                  <span className="shrink-0 text-xs text-muted-foreground">
                    {metric.devices} {metric.devices === 1 ? "device" : "devices"}
                  </span>
                )}
              </li>
            );
          })}
          {(query.data?.more ?? 0) > 0 && (
            <li className="px-3 py-2 text-xs text-muted-foreground">
              {query.data!.more} more. Search to find them.
            </li>
          )}
        </ul>
      </div>
    </div>
  );
}
