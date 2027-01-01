import { useEffect, useId, useRef, useState } from "react";
import { useInfiniteQuery, useQueries } from "@tanstack/react-query";
import { Check, Search, X } from "lucide-react";

import { getDevice, listDevices, type ConnectivityStatus, type Device } from "@/api/fleet";
import { Button } from "@/components/ui/button";
import { Loading } from "@/components/ui/loading";
import { cn } from "@/lib/utils";

const PAGE_SIZE = 50;
/** Chosen devices shown by name above the list; the rest are counted. */
const CHIPS_SHOWN = 8;

type StatusFilter = "all" | ConnectivityStatus;

const STATUS_FILTERS: { id: StatusFilter; label: string }[] = [
  { id: "all", label: "All" },
  { id: "online", label: "Online" },
  { id: "offline", label: "Offline" },
];

const DOT: Record<ConnectivityStatus, string> = {
  online: "bg-aurora",
  offline: "bg-ember",
  never_seen: "bg-muted-foreground",
};

const STATUS_TEXT: Record<ConnectivityStatus, string> = {
  online: "Online",
  offline: "Offline",
  never_seen: "Never seen",
};

function useDebounced<T>(value: T, ms: number): T {
  const [settled, setSettled] = useState(value);
  useEffect(() => {
    const timer = setTimeout(() => setSettled(value), ms);
    return () => clearTimeout(timer);
  }, [value, ms]);
  return settled;
}

export type DevicePickerProps = {
  token: string;
  organizationId: string;
  /** Chosen device ids. */
  value: string[];
  /** ``devices`` holds the chosen devices this picker has loaded (not always all of them). */
  onChange: (ids: string[], devices: Device[]) => void;
  /** Names the caller already has, by device id: these are not looked up. */
  names?: Map<string, string>;
  /** Names the search box and the list for screen readers. */
  label: string;
  /** Pick one device (radio rows) instead of several. */
  single?: boolean;
  disabled?: boolean;
  /** Only enabled devices (the API's ``enabled`` filter). */
  enabledOnly?: boolean;
  /** Shown when nothing matches and there is no search. */
  emptyText?: string;
  /** Height of the scrolling list. */
  listClassName?: string;
  /** For filter bars: the list opens only while the search box is in use. */
  compact?: boolean;
  /** For forms: compact, and the list opens over what is below instead of moving it. */
  floating?: boolean;
};

/**
 * Search, filter and pick devices from a list of any length.
 *
 * Never put devices in a ``<select>``: a fleet can hold thousands. This searches on the
 * server, loads 50 at a time, and keeps what is chosen visible above the list.
 */
export function DevicePicker({
  token,
  organizationId,
  value,
  onChange,
  names,
  label,
  single = false,
  disabled = false,
  enabledOnly = false,
  emptyText = "No devices yet.",
  listClassName,
  floating = false,
  compact = floating,
}: DevicePickerProps) {
  const listId = useId();
  const [focused, setFocused] = useState(false);
  const [search, setSearch] = useState("");
  const [status, setStatus] = useState<StatusFilter>("all");
  const term = useDebounced(search.trim(), 250);
  // Every device seen, so chosen ones keep their name when they scroll out of the results.
  const seen = useRef(new Map<string, Device>());

  const pages = useInfiniteQuery({
    queryKey: ["device-picker", organizationId, token, term, status, enabledOnly],
    queryFn: ({ pageParam }) =>
      listDevices(token, organizationId, {
        search: term || undefined,
        status: status === "all" ? undefined : status,
        enabled: enabledOnly ? true : undefined,
        sort: "name",
        order: "asc",
        page: pageParam,
        page_size: PAGE_SIZE,
      }),
    initialPageParam: 1,
    getNextPageParam: (last) =>
      last.page * last.page_size < last.total ? last.page + 1 : undefined,
    enabled: Boolean(token && organizationId),
  });
  // Offset pages can overlap when devices are added between loads: keep each device once.
  const devices = [
    ...new Map(
      (pages.data?.pages.flatMap((page) => page.items) ?? []).map((d) => [d.id, d]),
    ).values(),
  ];
  const total = pages.data?.pages[0]?.total ?? 0;
  for (const device of devices) {
    seen.current.set(device.id, device);
  }

  // Shown chips without a name yet (Deploy again, an edited rule): ask for it.
  const unknown = value
    .slice(0, CHIPS_SHOWN)
    .filter((id) => !seen.current.has(id) && !names?.has(id));
  const lookups = useQueries({
    queries: unknown.map((id) => ({
      queryKey: ["device-picker-name", organizationId, token, id],
      queryFn: () => getDevice(token, organizationId, id),
      enabled: Boolean(token),
      retry: false,
      staleTime: 60_000,
    })),
  });
  for (const lookup of lookups) {
    if (lookup.data) {
      seen.current.set(lookup.data.id, lookup.data);
    }
  }

  const chosen = new Set(value);
  const emit = (ids: string[]) =>
    onChange(
      ids,
      ids.flatMap((id) => {
        const device = seen.current.get(id);
        return device ? [device] : [];
      }),
    );
  const toggle = (id: string) => {
    if (single) {
      setSearch("");
      emit(chosen.has(id) ? [] : [id]);
      return;
    }
    emit(chosen.has(id) ? value.filter((v) => v !== id) : [...value, id]);
  };
  const shownIds = devices.map((device) => device.id);
  const allShownChosen = shownIds.length > 0 && shownIds.every((id) => chosen.has(id));
  const nameOf = (id: string) =>
    seen.current.get(id)?.name ?? names?.get(id) ?? `device ${id.slice(0, 8)}`;
  const filtering = term !== "" || status !== "all";
  // One device chosen in single mode: show it, not the list. Clearing it brings the list back.
  const showList =
    !disabled &&
    !(single && value.length > 0) &&
    (!compact || focused || (search !== "" && !floating));

  return (
    <div
      className={cn("space-y-2", disabled && "opacity-60")}
      onFocus={() => setFocused(true)}
      // Compact: a click inside must not blur the search box, or the list closes mid-click
      // (Safari does not focus buttons on click, so the blur has no related target).
      onMouseDown={(event) => {
        if (compact && !(event.target instanceof HTMLInputElement)) event.preventDefault();
      }}
      onKeyDown={(event) => {
        if (floating && event.key === "Escape") setFocused(false);
      }}
      onBlur={(event) => {
        if (!event.currentTarget.contains(event.relatedTarget as Node | null)) setFocused(false);
      }}
    >
      {value.length > 0 && (
        <div className="flex flex-wrap items-center gap-1.5" aria-label={`${label}: chosen`}>
          {value.slice(0, CHIPS_SHOWN).map((id) => (
            <span
              key={id}
              className="inline-flex max-w-[14rem] items-center gap-1 rounded-full border border-border bg-secondary py-0.5 pl-2.5 pr-1 text-xs"
            >
              <span className="truncate" title={nameOf(id)}>
                {nameOf(id)}
              </span>
              {!disabled && (
                <button
                  type="button"
                  className="rounded-full p-0.5 text-muted-foreground hover:bg-background hover:text-foreground"
                  aria-label={`Remove ${nameOf(id)}`}
                  onClick={() => toggle(id)}
                >
                  <X className="h-3 w-3" />
                </button>
              )}
            </span>
          ))}
          {value.length > CHIPS_SHOWN && (
            <span className="text-xs text-muted-foreground">
              +{value.length - CHIPS_SHOWN} more
            </span>
          )}
          {!disabled && !single && value.length > 1 && (
            <button
              type="button"
              className="ml-1 text-xs text-link hover:underline"
              onClick={() => emit([])}
            >
              Clear all
            </button>
          )}
        </div>
      )}

      {!disabled && !(single && value.length > 0) && (
        <div
          className={cn(
            "rounded-md border border-border",
            floating ? "relative" : "overflow-hidden",
          )}
        >
          <div
            className={cn(
              "flex flex-wrap items-center gap-2 bg-muted/30 p-2",
              showList && "border-b border-border",
            )}
          >
            <div className="relative min-w-[10rem] flex-1">
              <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted-foreground" />
              <input
                type="search"
                aria-label={label}
                aria-controls={listId}
                placeholder="Search devices"
                title="Search by name, hostname, serial number or MAC address"
                value={search}
                onClick={() => setFocused(true)}
                onChange={(event) => {
                  setFocused(true);
                  setSearch(event.target.value);
                }}
                className="h-8 w-full rounded-md border border-input bg-field pl-8 pr-2 text-sm placeholder:text-muted-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
              />
            </div>
            {showList && (
              <div className="flex gap-1" role="group" aria-label="Filter by status">
                {STATUS_FILTERS.map((filter) => (
                  <button
                    key={filter.id}
                    type="button"
                    aria-pressed={status === filter.id}
                    onClick={() => setStatus(filter.id)}
                    className={cn(
                      "h-8 rounded-md px-2.5 text-xs",
                      status === filter.id
                        ? "bg-primary text-primary-foreground"
                        : "text-muted-foreground hover:bg-secondary hover:text-foreground",
                    )}
                  >
                    {filter.label}
                  </button>
                ))}
              </div>
            )}
          </div>

          {showList && (
            <div
              className={cn(
                floating &&
                  "absolute inset-x-[-1px] top-full z-30 rounded-b-md border border-border bg-background shadow-lg",
              )}
            >
              <div className="flex items-center justify-between gap-2 px-3 py-1.5 text-xs text-muted-foreground">
                {pages.isLoading ? (
                  <Loading size="sm" label="Loading devices…" className="text-xs" />
                ) : (
                  <span aria-live="polite">
                    {`${total.toLocaleString()} ${total === 1 ? "device" : "devices"}${filtering ? " match" : ""}${
                      value.length > 0 ? ` · ${value.length.toLocaleString()} chosen` : ""
                    }`}
                  </span>
                )}
                {!single && devices.length > 1 && (
                  <button
                    type="button"
                    className="text-link hover:underline"
                    onClick={() =>
                      emit(
                        allShownChosen
                          ? value.filter((id) => !shownIds.includes(id))
                          : [...value, ...shownIds.filter((id) => !chosen.has(id))],
                      )
                    }
                  >
                    {allShownChosen ? "Unselect shown" : `Select shown (${devices.length})`}
                  </button>
                )}
              </div>

              <ul
                id={listId}
                role="listbox"
                aria-label={label}
                aria-multiselectable={!single}
                className={cn("max-h-64 overflow-y-auto border-t border-border", listClassName)}
              >
                {pages.isError && (
                  <li className="flex items-center justify-between gap-2 px-3 py-3 text-sm text-destructive">
                    Could not load devices.
                    <button
                      type="button"
                      className="text-link hover:underline"
                      onClick={() => void pages.refetch()}
                    >
                      Try again
                    </button>
                  </li>
                )}
                {pages.data && devices.length === 0 && (
                  <li className="px-3 py-3 text-sm text-muted-foreground">
                    {filtering ? "No device matches." : emptyText}
                  </li>
                )}
                {devices.map((device) => {
                  const on = chosen.has(device.id);
                  const detail = device.hostname || device.local_ip || device.serial_number;
                  return (
                    <li
                      key={device.id}
                      role="option"
                      aria-selected={on}
                      aria-label={device.name}
                      tabIndex={0}
                      onClick={() => toggle(device.id)}
                      onKeyDown={(event) => {
                        if (event.key === " " || event.key === "Enter") {
                          event.preventDefault();
                          toggle(device.id);
                        }
                      }}
                      className={cn(
                        "flex cursor-pointer items-center gap-3 px-3 py-1.5 text-sm outline-none hover:bg-secondary focus-visible:bg-secondary",
                        on && "bg-primary/10",
                      )}
                    >
                      <span
                        aria-hidden
                        className={cn(
                          "flex h-4 w-4 shrink-0 items-center justify-center border",
                          single ? "rounded-full" : "rounded",
                          on ? "border-primary bg-primary text-primary-foreground" : "border-input",
                        )}
                      >
                        {on && <Check className="h-3 w-3" />}
                      </span>
                      <span className="min-w-0 flex-1">
                        <span className="block truncate font-medium" title={device.name}>
                          {device.name}
                        </span>
                        {detail && (
                          <span
                            className="block truncate text-xs text-muted-foreground"
                            title={detail}
                          >
                            {detail}
                          </span>
                        )}
                      </span>
                      <span className="flex shrink-0 items-center gap-1.5 text-xs text-muted-foreground">
                        <span
                          aria-hidden
                          className={cn("h-2 w-2 rounded-full", DOT[device.status])}
                        />
                        {device.is_enabled ? STATUS_TEXT[device.status] : "Disabled"}
                      </span>
                    </li>
                  );
                })}
                {pages.hasNextPage && (
                  <li className="p-2 text-center">
                    <Button
                      type="button"
                      variant="ghost"
                      size="sm"
                      disabled={pages.isFetchingNextPage}
                      onClick={() => void pages.fetchNextPage()}
                    >
                      {pages.isFetchingNextPage
                        ? "Loading…"
                        : `Show more (${(total - devices.length).toLocaleString()} left)`}
                    </Button>
                  </li>
                )}
              </ul>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
