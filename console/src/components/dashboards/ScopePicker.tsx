import { useId } from "react";
import { useQuery } from "@tanstack/react-query";

import { listDeviceGroups } from "@/api/fleet/deviceGroups";
import { DevicePicker } from "@/components/fleet/DevicePicker";
import { SHOWS, type DashboardScope, type Show } from "@/lib/dashboardScope";
import { cn } from "@/lib/utils";
import { selectClass } from "@/pages/rules/shared";

const MODES: { mode: DashboardScope["mode"]; label: string }[] = [
  { mode: "device", label: "One device" },
  { mode: "group", label: "Device group" },
  { mode: "all", label: "All devices" },
];

/** One device, a group or all devices, and for several how they are shown together. */
export function ScopePicker({
  token,
  organizationId,
  label,
  value,
  onChange,
  show,
  onShow,
}: {
  token: string;
  organizationId: string;
  label: string;
  value: DashboardScope;
  onChange: (scope: DashboardScope) => void;
  show?: Show;
  /** Leave out where only the devices are chosen. */
  onShow?: (show: Show) => void;
}) {
  const id = useId();
  const groups = useQuery({
    queryKey: ["device-groups", organizationId, token],
    queryFn: () => listDeviceGroups(token, organizationId),
    enabled: value.mode === "group",
  });
  return (
    <div className="flex flex-wrap items-start gap-3">
      <div
        role="radiogroup"
        aria-label={label}
        className="inline-flex shrink-0 rounded-md border border-border bg-field p-0.5"
      >
        {MODES.map((option) => (
          <button
            key={option.mode}
            type="button"
            role="radio"
            aria-checked={value.mode === option.mode}
            onClick={() =>
              value.mode !== option.mode &&
              onChange(option.mode === "all" ? { mode: "all" } : { mode: option.mode, id: null })
            }
            className={cn(
              "h-8 rounded px-3 text-xs font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
              value.mode === option.mode
                ? "bg-primary text-primary-foreground"
                : "text-muted-foreground hover:bg-[var(--tab-hover)] hover:text-foreground",
            )}
          >
            {option.label}
          </button>
        ))}
      </div>
      {value.mode === "device" && (
        <div className="min-w-0 max-w-md flex-1 basis-56">
          <DevicePicker
            token={token}
            organizationId={organizationId}
            label={`${label}: device`}
            single
            compact
            value={value.id ? [value.id] : []}
            onChange={(ids) => onChange({ mode: "device", id: ids[0] ?? null })}
          />
        </div>
      )}
      {value.mode === "group" && (
        <select
          aria-label={`${label}: group`}
          className={cn(selectClass, "mt-0 h-9 w-auto min-w-44 max-w-full py-0")}
          value={value.id ?? ""}
          onChange={(event) => onChange({ mode: "group", id: event.target.value || null })}
        >
          <option value="">
            {groups.isLoading
              ? "Loading groups…"
              : groups.isError
                ? "Could not load groups"
                : groups.data?.length === 0
                  ? "No groups yet"
                  : "Choose a group"}
          </option>
          {(groups.data ?? []).map((group) => (
            <option key={group.id} value={group.id}>
              {group.name}
            </option>
          ))}
          {/* Deleted, or outside what this person may see. */}
          {value.id && groups.data && !groups.data.some((g) => g.id === value.id) && (
            <option value={value.id}>Unavailable group</option>
          )}
        </select>
      )}
      {value.mode !== "device" && onShow && (
        <div className="flex items-center gap-2 text-sm">
          <label htmlFor={`${id}-show`} className="text-muted-foreground">
            Show
          </label>
          <select
            id={`${id}-show`}
            className={cn(selectClass, "mt-0 h-9 w-auto py-0")}
            value={show ?? ""}
            onChange={(event) => onShow((event.target.value || null) as Show)}
          >
            {SHOWS.map((option) => (
              <option key={option.label} value={option.value ?? ""}>
                {option.label}
              </option>
            ))}
          </select>
        </div>
      )}
    </div>
  );
}
