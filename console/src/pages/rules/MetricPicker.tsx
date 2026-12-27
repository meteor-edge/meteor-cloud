import { Fragment, useEffect, useId, useRef, useState } from "react";

import { useQuery } from "@tanstack/react-query";

import { listMetrics } from "@/api/dashboards";
import type { Metric } from "@/api/rules";
import { Input } from "@/components/ui/input";
import { cn } from "@/lib/utils";

import { DEVICE_ITSELF, formatNumber, useDebounced } from "./shared";

const FIELD = /^[A-Za-z0-9_~-]+(\.[A-Za-z0-9_~-]+)*$/;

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
  /** Only this app and these streams: all conditions of a rule read the same data. */
  only?: { application_id: string; streams: string[] };
};

/** The app data a rule reads already. Without an application: any app that uses the streams. */
export type ReadsApp = { application_id?: string; streams: string[] };

const words = (text: string) => text.toLowerCase().split(/\s+/).filter(Boolean);
const matches = (m: MetricOption, search: string[]) => {
  const text =
    `${m.field} ${m.label} ${m.group} ${m.description} ${m.app?.name ?? ""}`.toLowerCase();
  return search.every((w) => text.includes(w));
};
const sourceKey = (m: MetricOption) =>
  m.app ? `${m.app.application_id} ${m.app.stream}` : "device";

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
    // While someone types. Metrics of other devices or of another app are not offered.
    placeholderData: (previous, query) =>
      JSON.stringify(query?.queryKey[2]) === JSON.stringify(apps) ? previous : undefined,
    retry: false,
  });
  const loading =
    Boolean(apps && open) && (query.isPlaceholderData || query.isLoading || term !== search.trim());
  const all: MetricOption[] = (query.data?.metrics ?? []).flatMap((m) =>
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
    // While the list still answers the words typed before, only what fits the new ones.
    list: loading ? all.filter((m) => matches(m, words(search))) : all,
    loading,
    /** Nothing is known yet, not even for earlier words. */
    first: Boolean(apps && open) && query.isLoading,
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

/** Lower is a better match. */
function rank(m: MetricOption, search: string[]): number {
  const label = m.label.toLowerCase();
  const own = search.every((w) => label.includes(w) || m.field.toLowerCase().includes(w));
  const fit = !own ? 2 : label.startsWith(search[0]) ? 0 : 1;
  return fit + (m.devices === 0 ? 3 : 0);
}

const optionKey = (m: MetricOption) => `${sourceKey(m)} ${m.field}`;
const CUSTOM = "custom";
/** The device as a source: any of its readings stands for it. */
const deviceItself = (metrics: Metric[]): MetricOption => ({
  field: metrics[0]?.field ?? "cpu_percent",
  label: DEVICE_ITSELF,
  unit: "",
  group: "",
  description: "",
  suggested_operator: "gt",
  suggested_value: 80,
  devices: 1,
  min: null,
  max: null,
});

const PLACES = [
  { id: "all", label: "All" },
  { id: "apps", label: "Apps" },
  { id: "device", label: "Device" },
] as const;

/** Search box over everything the devices and their apps have sent, grouped by where it comes from. */
export function MetricPicker({
  metrics,
  apps,
  value,
  valueLabel,
  source,
  sourceTitle = source,
  sources,
  reads,
  note,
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
  /** Where the chosen metric comes from, shown next to it. */
  source?: string;
  /** The same in full, shown on hover. */
  sourceTitle?: string;
  /** Pick where data comes from (the device or an app's stream) instead of one number. */
  sources?: boolean;
  /** A typed name is a field of this app data, whatever else has the same name. */
  reads?: ReadsApp;
  /** Why something may be missing from the list. */
  note?: string;
  onChange: (field: string, metric?: MetricOption) => void;
  label: string;
  disabled?: boolean;
}) {
  const id = useId();
  const root = useRef<HTMLDivElement>(null);
  const [open, setOpen] = useState(false);
  const [search, setSearch] = useState("");
  const [marked, setMarked] = useState("");
  const [place, setPlace] = useState<(typeof PLACES)[number]["id"]>("all");
  const named = !open && value !== "" && source;
  const shown = valueLabel ?? metrics.find((m) => m.field === value)?.label ?? value;

  useEffect(() => {
    if (!open) return;
    const close = (event: MouseEvent) => {
      if (!root.current?.contains(event.target as Node)) setOpen(false);
    };
    document.addEventListener("mousedown", close);
    return () => document.removeEventListener("mousedown", close);
  }, [open]);

  const appMetrics = useAppMetrics(apps, search, open);
  const filters = Boolean(apps && !apps.only && !sources);
  const shownPlace = filters ? place : "all"; // a filter that is not on screen hides nothing
  const term = words(search);
  const own: MetricOption[] = sources
    ? // Not for one condition of several that read an app.
      (apps?.only ? [] : [deviceItself(metrics)]).filter((m) => matches(m, term))
    : metrics
        .filter((m) => matches(m, term))
        // Metrics devices report come first.
        .sort((a, b) => Number(b.devices > 0) - Number(a.devices > 0));
  const byPlace: MetricOption[] = [
    ...(shownPlace === "device" ? [] : appMetrics.list),
    // Not before the first app metrics are there: they go above, and would move these.
    ...(shownPlace === "apps" || (shownPlace === "all" && appMetrics.first) ? [] : own),
  ];
  // Browsing: one block for each app stream, in the order the server found them, then the device.
  const blocks = new Map<string, MetricOption[]>();
  for (const m of byPlace) blocks.set(sourceKey(m), [...(blocks.get(sourceKey(m)) ?? []), m]);
  const browsed = [...blocks.values()].flatMap((b) => (sources ? b.slice(0, 1) : b));
  // Searching: one list, metrics whose own name fits before those of an app whose name fits.
  const searching = !sources && term.length > 0;
  const found = (searching ? browsed.sort((a, b) => rank(a, term) - rank(b, term)) : browsed).slice(
    0,
    300,
  );
  // An app's stream matters only when the app has several.
  const streams = new Map<string, Set<string>>();
  for (const { app } of byPlace)
    if (app)
      streams.set(
        app.application_id,
        (streams.get(app.application_id) ?? new Set()).add(app.stream),
      );
  const streamOf = ({ app }: MetricOption) => {
    const all = [...((app && streams.get(app.application_id)) ?? [])];
    if (!app || all.length < 2) return "";
    // "alerts" of app.alerts and app.metrics says enough.
    const last = (stream: string) => stream.split(".").pop()!;
    return new Set(all.map(last)).size === all.length ? last(app.stream) : app.stream;
  };
  const custom = search.trim();
  // For a number nothing has sent yet.
  const offerCustom =
    !sources &&
    shownPlace === "all" &&
    FIELD.test(custom) &&
    !appMetrics.loading &&
    !found.some(
      ({ field, app }) =>
        field === custom &&
        (!reads ||
          (app &&
            reads.streams.includes(app.stream) &&
            [undefined, app.application_id].includes(reads.application_id))),
    );
  // The marked option stays marked when others arrive around it.
  const cursor = Math.max(
    0,
    marked === CUSTOM ? found.length : found.findIndex((m) => optionKey(m) === marked),
  );
  const mark = (index: number) => {
    const last = found.length - 1 + Number(offerCustom);
    const next = Math.min(Math.max(index, 0), last);
    setMarked(found[next] ? optionKey(found[next]) : offerCustom ? CUSTOM : "");
  };
  const narrowed = Boolean(apps?.deviceId || apps?.groupId);

  const choose = (field: string, metric?: MetricOption) => {
    onChange(field, metric);
    setOpen(false);
    setSearch("");
  };

  return (
    <div
      className="relative"
      ref={root}
      onBlur={(event) => {
        if (!root.current?.contains(event.relatedTarget as Node)) setOpen(false);
      }}
      onKeyDown={(event) => {
        if (event.key === "Escape") setOpen(false);
      }}
    >
      <Input
        role="combobox"
        aria-label={label}
        aria-expanded={open}
        aria-controls={`${id}-list`}
        aria-autocomplete="list"
        aria-activedescendant={
          open && (found[cursor] || offerCustom) ? `${id}-${cursor}` : undefined
        }
        disabled={disabled}
        placeholder={sources ? "Search apps…" : "Search metrics, for example power"}
        aria-describedby={named ? `${id}-source` : undefined}
        title={named ? `${shown}, sent by ${sourceTitle}` : undefined}
        // Room for the source and no more, so the metric's name keeps the rest.
        style={named ? { paddingRight: `calc(1.25rem + min(${source.length}ch, 45%))` } : undefined}
        value={open ? search : shown}
        onFocus={() => {
          setOpen(true);
          setSearch("");
          setMarked("");
        }}
        onChange={(event) => {
          setSearch(event.target.value);
          setOpen(true);
          setMarked("");
        }}
        onKeyDown={(event) => {
          if (event.key === "ArrowDown") {
            event.preventDefault();
            setOpen(true);
            mark(cursor + 1);
          }
          if (event.key === "ArrowUp") {
            event.preventDefault();
            mark(cursor - 1);
          }
          if (event.key === "Enter" && open) {
            event.preventDefault();
            if (found[cursor]) choose(found[cursor].field, found[cursor]);
            else if (offerCustom) choose(custom);
          }
        }}
      />
      {named && (
        <span
          id={`${id}-source`}
          className="pointer-events-none absolute inset-y-0 right-3 flex max-w-[45%] items-center text-xs text-muted-foreground"
        >
          <span className="truncate">{source}</span>
        </span>
      )}
      {open && (
        <div className="absolute z-30 mt-1 w-full min-w-72 overflow-hidden rounded-md border border-border bg-background shadow-lg sm:min-w-96">
          {filters && (
            <div
              role="group"
              aria-label="Show metrics of"
              className="flex gap-1 border-b border-border p-1.5"
            >
              {PLACES.map((p) => (
                <button
                  key={p.id}
                  type="button"
                  aria-pressed={shownPlace === p.id}
                  className={cn(
                    "rounded px-2.5 py-1 text-xs font-medium",
                    shownPlace === p.id
                      ? "bg-secondary text-foreground"
                      : "text-muted-foreground hover:text-foreground",
                  )}
                  // The search box keeps the focus.
                  onMouseDown={(event) => event.preventDefault()}
                  onClick={() => {
                    setPlace(p.id);
                    setMarked("");
                  }}
                >
                  {p.label}
                </button>
              ))}
            </div>
          )}
          <ul
            id={`${id}-list`}
            role="listbox"
            aria-label={`${label} options`}
            className="max-h-72 overflow-y-auto pb-1"
          >
            {found.map((metric, index) => {
              const first = index === 0 || sourceKey(found[index - 1]) !== sourceKey(metric);
              const unused = metric.devices === 0;
              return (
                <Fragment key={optionKey(metric)}>
                  {first && !sources && !searching && (
                    <li
                      role="presentation"
                      className="flex min-w-0 items-baseline gap-2 px-3 pb-1 pt-2.5 text-xs"
                    >
                      <span className="shrink-0 font-semibold">{metric.app?.name ?? "Device"}</span>
                      <span className="truncate text-muted-foreground">{streamOf(metric)}</span>
                    </li>
                  )}
                  <li
                    id={`${id}-${index}`}
                    role="option"
                    aria-selected={!sources && metric.field === value}
                    title={[
                      !sources && metric.label,
                      metric.app?.name ?? "Device",
                      metric.app?.stream,
                      !sources && metric.field,
                    ]
                      .filter(Boolean)
                      .join(" · ")}
                    className={cn(
                      "flex cursor-pointer items-baseline justify-between gap-3 px-3 py-1.5 text-sm",
                      index === cursor ? "bg-secondary" : "hover:bg-secondary",
                      unused && "text-muted-foreground",
                    )}
                    onMouseDown={(event) => event.preventDefault()}
                    onClick={() => choose(metric.field, metric)}
                  >
                    {sources ? (
                      <>
                        <span className="shrink-0">{metric.app?.name ?? DEVICE_ITSELF}</span>
                        <span className="truncate text-xs text-muted-foreground">
                          {streamOf(metric)}
                        </span>
                      </>
                    ) : (
                      <>
                        <span className="min-w-0 truncate">
                          {metric.label}
                          {metric.unit && (
                            <span className="text-muted-foreground"> {metric.unit}</span>
                          )}
                        </span>
                        <span
                          className={cn(
                            "text-xs text-muted-foreground",
                            searching ? "max-w-[55%] shrink-0 truncate" : "shrink-0",
                          )}
                        >
                          {searching
                            ? [metric.app?.name ?? "Device", streamOf(metric)]
                                .filter(Boolean)
                                .join(" · ")
                            : range(metric, narrowed)}
                        </span>
                      </>
                    )}
                  </li>
                </Fragment>
              );
            })}
            {offerCustom && (
              <li
                id={`${id}-${found.length}`}
                role="option"
                aria-selected={false}
                className={cn(
                  "cursor-pointer px-3 py-2 text-sm hover:bg-secondary",
                  cursor === found.length && "bg-secondary",
                )}
                onMouseDown={(event) => event.preventDefault()}
                onClick={() => choose(custom)}
              >
                <span className="block truncate" title={reads && source ? sourceTitle : undefined}>
                  Not listed yet? Use the name <code>{custom}</code>
                  {reads && source && ` of ${source}`}
                </span>
              </li>
            )}
            {appMetrics.loading && (
              <li className="px-3 py-2 text-sm text-muted-foreground">Loading app metrics…</li>
            )}
            {!appMetrics.loading && appMetrics.more > 0 && shownPlace !== "device" && (
              <li className="px-3 py-2 text-xs text-muted-foreground">
                {appMetrics.more} more app metrics. Search to find them.
              </li>
            )}
            {appMetrics.failed && (
              <li className="px-3 py-2 text-sm text-destructive">Could not load app metrics.</li>
            )}
            {found.length === 0 && !offerCustom && !appMetrics.loading && (
              <li className="px-3 py-2 text-sm text-muted-foreground">
                {custom ? "No metric matches. Try another word." : "Nothing was sent yet."}
              </li>
            )}
          </ul>
          {note && (
            <p className="border-t border-border px-3 py-2 text-xs text-muted-foreground">{note}</p>
          )}
        </div>
      )}
    </div>
  );
}
