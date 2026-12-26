import { useState, type ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { ChartLine, Hash, Table2 } from "lucide-react";

import type { DashboardRange, Panel, PanelDevices, PanelType } from "@/api/dashboards";
import { listDeviceGroups } from "@/api/fleet/deviceGroups";
import { DevicePicker } from "@/components/fleet/DevicePicker";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { isChosen, type DashboardScope } from "@/lib/dashboardScope";
import { MAX_PANEL_METRICS, newPanel } from "@/lib/dashboards";
import { cn } from "@/lib/utils";
import { errorText, selectClass } from "@/pages/rules/shared";

import { MetricPicker } from "./MetricPicker";
import { PanelView } from "./PanelView";
import { ScopePicker } from "./ScopePicker";

/** The server's limit. */
const MAX_DEVICES = 100;

const DEVICE_MODES: { mode: PanelDevices["mode"]; label: string; hint: string }[] = [
  {
    mode: "dashboard",
    label: "What is chosen at the top",
    hint: "One device, a group or all: one dashboard for each",
  },
  { mode: "devices", label: "Devices I pick", hint: "Always the same ones" },
  { mode: "group", label: "A device group", hint: "New devices in the group join by themselves" },
  { mode: "all", label: "All devices", hint: "The whole organization" },
];

const TYPES: { type: PanelType; label: string; hint: string; icon: typeof Hash }[] = [
  { type: "line", label: "Line", hint: "How it changes over time", icon: ChartLine },
  { type: "number", label: "Number", hint: "The newest value, large", icon: Hash },
  { type: "table", label: "Table", hint: "The newest value per device", icon: Table2 },
];

function Step({ n, title, children }: { n: number; title: string; children: ReactNode }) {
  return (
    <fieldset className="min-w-0 space-y-2">
      <legend className="mb-2 text-sm font-semibold">
        {n}. {title}
      </legend>
      {children}
    </fieldset>
  );
}

/** Add or change a panel: what, for which devices, how. The preview shows real data. */
export function PanelEditor({
  token,
  organizationId,
  panel,
  scope,
  range,
  onSave,
  onClose,
}: {
  token: string;
  organizationId: string;
  /** Leave out to add one. */
  panel?: Panel;
  scope: DashboardScope;
  range: DashboardRange;
  onSave: (panel: Panel) => void;
  onClose: () => void;
}) {
  const [draft, setDraft] = useState<Panel>(() => panel ?? newPanel());
  // With nothing chosen at the top the preview needs something; it is not saved.
  const [previewScope, setPreviewScope] = useState<DashboardScope>(scope);
  const set = (change: Partial<Panel>) => setDraft((current) => ({ ...current, ...change }));
  const { devices, metrics, type } = draft;
  const groups = useQuery({
    queryKey: ["device-groups", organizationId, token],
    queryFn: () => listDeviceGroups(token, organizationId),
    enabled: devices.mode === "group",
  });
  const tooMany = devices.device_ids.length > MAX_DEVICES;
  const missing =
    metrics.length === 0
      ? "Choose at least one metric."
      : devices.mode === "devices" && devices.device_ids.length === 0
        ? "Choose at least one device."
        : tooMany
          ? `Choose at most ${MAX_DEVICES} devices, or use a group.`
          : devices.mode === "group" && !devices.device_group_id
            ? "Choose a group."
            : "";
  const follows = devices.mode === "dashboard";
  const several =
    devices.mode === "all" ||
    devices.mode === "group" ||
    (devices.mode === "devices" && devices.device_ids.length > 1);

  return (
    <Dialog title={panel ? "Edit panel" : "Add panel"} onClose={onClose} className="max-w-5xl">
      <div className="grid gap-6 lg:grid-cols-2">
        <div className="min-w-0 space-y-6">
          <Step n={1} title="What to show">
            <MetricPicker
              token={token}
              organizationId={organizationId}
              value={metrics}
              max={MAX_PANEL_METRICS}
              onChange={(next) =>
                // A number shows one metric.
                set({
                  metrics: next,
                  type: type === "number" && next.length > 1 ? "line" : type,
                })
              }
            />
          </Step>

          <Step n={2} title="For which devices">
            <div className="grid gap-2 sm:grid-cols-2">
              {DEVICE_MODES.map((option) => (
                <label
                  key={option.mode}
                  className={cn(
                    "flex cursor-pointer items-start gap-2 rounded-md border border-border p-2.5 text-sm hover:bg-secondary",
                    devices.mode === option.mode && "border-primary bg-primary/10",
                  )}
                >
                  <input
                    type="radio"
                    name="panel-devices"
                    className="mt-1"
                    checked={devices.mode === option.mode}
                    onChange={() =>
                      set({
                        devices: { mode: option.mode, device_ids: [], device_group_id: null },
                      })
                    }
                  />
                  <span className="min-w-0">
                    <span className="block font-medium">{option.label}</span>
                    <span className="block text-xs text-muted-foreground">{option.hint}</span>
                  </span>
                </label>
              ))}
            </div>
            {devices.mode === "devices" && (
              <DevicePicker
                token={token}
                organizationId={organizationId}
                label="Devices on this panel"
                value={devices.device_ids}
                onChange={(ids) => set({ devices: { ...devices, device_ids: ids } })}
                listClassName="max-h-48"
              />
            )}
            {devices.mode === "group" && (
              <select
                aria-label="Device group"
                className={selectClass}
                value={devices.device_group_id ?? ""}
                onChange={(event) =>
                  set({ devices: { ...devices, device_group_id: event.target.value || null } })
                }
              >
                <option value="">
                  {groups.isLoading
                    ? "Loading groups…"
                    : groups.data?.length === 0
                      ? "No groups yet"
                      : "Choose a group"}
                </option>
                {(groups.data ?? []).map((group) => (
                  <option key={group.id} value={group.id}>
                    {group.name}
                  </option>
                ))}
              </select>
            )}
            {devices.mode === "group" && groups.isError && (
              <p className="text-sm text-destructive" role="alert">
                {errorText(groups.error, "Could not load the groups.")}{" "}
                <button
                  type="button"
                  className="text-link hover:underline"
                  onClick={() => void groups.refetch()}
                >
                  Try again
                </button>
              </p>
            )}
          </Step>

          <Step n={3} title="How it looks">
            <div className="grid grid-cols-3 gap-2" role="radiogroup" aria-label="Panel type">
              {TYPES.map((option) => {
                const blocked = option.type === "number" && metrics.length > 1;
                return (
                  <button
                    key={option.type}
                    type="button"
                    role="radio"
                    aria-checked={type === option.type}
                    disabled={blocked}
                    title={blocked ? "A number shows one metric" : undefined}
                    onClick={() => set({ type: option.type })}
                    className={cn(
                      "flex flex-col items-start rounded-md border border-border p-2.5 text-left text-sm hover:bg-secondary disabled:cursor-not-allowed disabled:opacity-50",
                      type === option.type && "border-primary bg-primary/10",
                    )}
                  >
                    <option.icon className="mb-1 h-4 w-4" aria-hidden />
                    <span className="block font-medium">{option.label}</span>
                    <span className="block text-xs text-muted-foreground">{option.hint}</span>
                  </button>
                );
              })}
            </div>
            {type === "line" && several && (
              <label className="flex items-center gap-2 text-sm">
                <input
                  type="checkbox"
                  checked={draft.combine}
                  onChange={(event) => set({ combine: event.target.checked })}
                />
                One line for all devices together
              </label>
            )}
            {((type === "line" && (follows || (several && draft.combine))) ||
              (type === "number" && (follows || several))) && (
              <label className="flex flex-wrap items-center gap-2 text-sm">
                {follows ? "For a group, show the" : "Show the"}
                <select
                  aria-label="How devices are combined"
                  className={cn(selectClass, "w-auto")}
                  value={draft.aggregate ?? ""}
                  onChange={(event) =>
                    set({ aggregate: (event.target.value || null) as Panel["aggregate"] })
                  }
                >
                  <option value="">value that suits the metric</option>
                  <option value="average">average</option>
                  <option value="highest">highest value</option>
                  <option value="lowest">lowest value</option>
                  <option value="total">total</option>
                </select>
              </label>
            )}
            {type === "table" && (follows || several) && (
              <label className="flex items-center gap-2 text-sm">
                Devices with the
                <select
                  aria-label="Order of devices"
                  className={cn(selectClass, "w-auto")}
                  value={draft.sort}
                  onChange={(event) => set({ sort: event.target.value as Panel["sort"] })}
                >
                  <option value="highest">highest value first</option>
                  <option value="lowest">lowest value first</option>
                </select>
              </label>
            )}
            <div className="grid gap-3 sm:grid-cols-[1fr_7rem]">
              <div>
                <Label htmlFor="panel-title">Title</Label>
                <Input
                  id="panel-title"
                  maxLength={120}
                  value={draft.title}
                  placeholder="Named after its metrics"
                  onChange={(event) => set({ title: event.target.value })}
                />
              </div>
              <div>
                <Label htmlFor="panel-unit">Unit</Label>
                <Input
                  id="panel-unit"
                  maxLength={16}
                  value={draft.unit ?? ""}
                  placeholder={draft.unit === "" ? "None" : "Automatic"}
                  disabled={draft.unit === ""}
                  onChange={(event) => set({ unit: event.target.value || null })}
                />
                <label className="mt-1.5 flex items-center gap-2 text-xs">
                  <input
                    type="checkbox"
                    checked={draft.unit === ""}
                    onChange={(event) => set({ unit: event.target.checked ? "" : null })}
                  />
                  No unit
                </label>
              </div>
            </div>
            <label className="flex items-center gap-2 text-sm">
              <input
                type="checkbox"
                checked={draft.width === 2}
                onChange={(event) => set({ width: event.target.checked ? 2 : 1 })}
              />
              Full width
            </label>
          </Step>
        </div>

        <div className="min-w-0 space-y-3 lg:sticky lg:top-0 lg:self-start">
          <p className="text-sm font-semibold">Preview</p>
          {missing ? (
            <p className="flex min-h-56 items-center justify-center rounded-lg border border-dashed border-border px-4 text-center text-sm text-muted-foreground">
              {missing}
            </p>
          ) : (
            <>
              {follows && !isChosen(scope) && (
                <ScopePicker
                  token={token}
                  organizationId={organizationId}
                  label="Devices for the preview"
                  value={previewScope}
                  onChange={setPreviewScope}
                />
              )}
              <PanelView
                token={token}
                organizationId={organizationId}
                panel={{ ...draft, width: 1 }}
                scope={isChosen(scope) ? scope : previewScope}
                deviceLink={null}
                range={range}
                actions={<></>}
              />
            </>
          )}
        </div>
      </div>
      <div className="mt-6 flex flex-wrap items-center justify-end gap-3">
        {missing && <p className="text-sm text-muted-foreground">{missing}</p>}
        <Button type="button" variant="secondary" onClick={onClose}>
          Cancel
        </Button>
        <Button
          type="button"
          disabled={Boolean(missing)}
          onClick={() =>
            onSave({ ...draft, title: draft.title.trim(), combine: draft.combine && several })
          }
        >
          {panel ? "Done" : "Add panel"}
        </Button>
      </div>
    </Dialog>
  );
}
