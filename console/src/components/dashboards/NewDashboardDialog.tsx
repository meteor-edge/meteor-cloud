import { useState, type FormEvent } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Activity, Router, SquareDashed } from "lucide-react";
import { useNavigate } from "react-router-dom";

import { createDashboard, listMetrics, type MetricRef } from "@/api/dashboards";
import { listDevices } from "@/api/fleet";
import { ApiError } from "@/api/http";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { isChosen, scopeDefaults, type DashboardScope } from "@/lib/dashboardScope";
import { deviceHealthPanels, groupPanels, MAX_PANELS, panelsFor } from "@/lib/dashboards";
import { cn } from "@/lib/utils";
import { errorText } from "@/pages/rules/shared";

import { MetricPicker } from "./MetricPicker";
import { ScopePicker } from "./ScopePicker";

type Start = "devices" | "health" | "empty";

const STARTS: { id: Start; label: string; hint: string; icon: typeof Router }[] = [
  {
    id: "devices",
    label: "From my devices",
    hint: "Pick from what one device or a group reports.",
    icon: Router,
  },
  {
    id: "health",
    label: "Device health",
    hint: "CPU, memory, disk and temperature, ready to use.",
    icon: Activity,
  },
  { id: "empty", label: "Empty", hint: "Add panels one by one.", icon: SquareDashed },
];

/** Chosen for the person when they start from a device; they add or remove the rest. */
const SUGGESTED = 6;

export function NewDashboardDialog({
  token,
  organizationId,
  initialDeviceId = null,
  onClose,
}: {
  token: string;
  organizationId: string;
  initialDeviceId?: string | null;
  onClose: () => void;
}) {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const [start, setStart] = useState<Start>("devices");
  const [name, setName] = useState<string | null>(null);
  const [scope, setScope] = useState<DashboardScope>({ mode: "device", id: initialDeviceId });
  const deviceId = scope.mode === "device" ? scope.id : null;
  const groupId = scope.mode === "group" ? scope.id : null;
  // null: what we suggest for the devices.
  const [picked, setPicked] = useState<MetricRef[] | null>(null);
  const reported = useQuery({
    queryKey: ["dashboard-metrics", organizationId, token, "", deviceId, groupId],
    queryFn: () => listMetrics(token, organizationId, { search: "", deviceId, groupId }),
    enabled: start === "devices" && isChosen(scope),
    retry: (count, error) => !(error instanceof ApiError) && count < 1,
  });
  // What apps send is why people come here; the device's own readings have a page already.
  const all = reported.data?.metrics ?? [];
  const suggested = [
    ...all.filter((m) => m.source === "app"),
    ...all.filter((m) => m.source === "device"),
  ].slice(0, SUGGESTED);
  const metrics = picked ?? suggested;
  const defaultName =
    start === "health"
      ? "Device health"
      : start === "devices"
        ? ([...new Set(suggested.map((m) => m.application_name).filter(Boolean))][0] ?? "")
        : "";
  const value = name ?? defaultName;

  const create = useMutation({
    mutationFn: async () => {
      // Device health opens on a device too, or half of it would ask for one.
      const first =
        start === "health"
          ? await listDevices(token, organizationId, { sort: "name", order: "asc", page_size: 1 })
          : null;
      return createDashboard(token, organizationId, {
        name: value.trim(),
        panels:
          start === "health"
            ? deviceHealthPanels()
            : start !== "devices"
              ? []
              : scope.mode === "device"
                ? panelsFor(metrics)
                : groupPanels(metrics),
        ...scopeDefaults(
          start === "devices" ? scope : { mode: "device", id: first?.items[0]?.id ?? null },
        ),
      });
    },
    onSuccess: () =>
      void queryClient.invalidateQueries({ queryKey: ["dashboards", organizationId] }),
  });
  const ready =
    value.trim() !== "" && (start !== "devices" || (isChosen(scope) && metrics.length > 0));

  function onSubmit(event: FormEvent) {
    event.preventDefault();
    if (!ready) return;
    create.mutate(undefined, {
      // Not when the dialog was closed in the meantime.
      onSuccess: (dashboard) =>
        navigate(
          `/organizations/${organizationId}/dashboards/${dashboard.id}${start === "empty" ? "?edit=1" : ""}`,
        ),
    });
  }

  return (
    <Dialog title="New dashboard" onClose={onClose} className="max-w-2xl">
      <form className="space-y-5" onSubmit={onSubmit}>
        <div className="grid gap-2 sm:grid-cols-3" role="radiogroup" aria-label="Start with">
          {STARTS.map((option) => (
            <button
              key={option.id}
              type="button"
              role="radio"
              aria-checked={start === option.id}
              onClick={() => setStart(option.id)}
              className={cn(
                "flex flex-col items-start rounded-md border border-border p-3 text-left text-sm hover:bg-secondary",
                start === option.id && "border-primary bg-primary/10",
              )}
            >
              <option.icon className="mb-1.5 h-4 w-4" aria-hidden />
              <span className="block font-medium">{option.label}</span>
              <span className="block text-xs text-muted-foreground">{option.hint}</span>
            </button>
          ))}
        </div>

        {start === "devices" && (
          <>
            <div>
              <p className="mb-2 text-sm font-medium">For</p>
              <ScopePicker
                token={token}
                organizationId={organizationId}
                label="Devices to start from"
                value={scope}
                onChange={(next) => {
                  setScope(next);
                  setPicked(null);
                }}
              />
              <p className="mt-2 text-xs text-muted-foreground">
                {scope.mode === "device"
                  ? "You can switch to another device or a group at any time."
                  : "Starts with a table of the devices with the highest values, then the group as one."}
              </p>
            </div>
            {isChosen(scope) && (
              <div>
                <p className="mb-2 text-sm font-medium">Metrics, one panel each</p>
                <MetricPicker
                  key={deviceId ?? groupId ?? "all"}
                  token={token}
                  organizationId={organizationId}
                  deviceId={deviceId}
                  groupId={groupId}
                  value={metrics}
                  // A group's dashboard starts with a table.
                  max={scope.mode === "device" ? MAX_PANELS : MAX_PANELS - 1}
                  onChange={setPicked}
                />
              </div>
            )}
          </>
        )}

        <div>
          <Label htmlFor="dashboard-name">Name</Label>
          <Input
            id="dashboard-name"
            maxLength={120}
            value={value}
            placeholder="For example Press line 2"
            onChange={(event) => setName(event.target.value)}
          />
        </div>
        {create.isError && (
          <p className="text-sm text-destructive" role="alert">
            {errorText(create.error, "Could not create the dashboard.")}
          </p>
        )}
        <div className="flex justify-end gap-2">
          <Button type="button" variant="secondary" onClick={onClose}>
            Cancel
          </Button>
          <Button type="submit" disabled={!ready || create.isPending}>
            Create dashboard
          </Button>
        </div>
      </form>
    </Dialog>
  );
}
