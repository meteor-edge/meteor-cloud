import { useState, type FormEvent } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Activity, Router, SquareDashed } from "lucide-react";
import { useNavigate } from "react-router-dom";

import { createDashboard, listMetrics, type MetricRef } from "@/api/dashboards";
import { listDevices } from "@/api/fleet";
import { ApiError } from "@/api/http";
import { DevicePicker } from "@/components/fleet/DevicePicker";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { deviceHealthPanels, MAX_PANELS, panelsFor } from "@/lib/dashboards";
import { cn } from "@/lib/utils";
import { errorText } from "@/pages/rules/shared";

import { MetricPicker } from "./MetricPicker";

type Start = "device" | "health" | "empty";

const STARTS: { id: Start; label: string; hint: string; icon: typeof Router }[] = [
  {
    id: "device",
    label: "From a device",
    hint: "Pick from what a device reports. Works for your other devices too.",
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
  const [start, setStart] = useState<Start>("device");
  const [name, setName] = useState<string | null>(null);
  const [deviceId, setDeviceId] = useState(initialDeviceId);
  // null: what we suggest for the device.
  const [picked, setPicked] = useState<MetricRef[] | null>(null);
  const reported = useQuery({
    queryKey: ["dashboard-metrics", organizationId, token, "", deviceId],
    queryFn: () => listMetrics(token, organizationId, { search: "", deviceId: deviceId }),
    enabled: start === "device" && Boolean(deviceId),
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
      : start === "device"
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
          start === "health" ? deviceHealthPanels() : start === "device" ? panelsFor(metrics) : [],
        default_device_id: start === "device" ? deviceId : (first?.items[0]?.id ?? null),
      });
    },
    onSuccess: (dashboard) => {
      void queryClient.invalidateQueries({ queryKey: ["dashboards", organizationId] });
      navigate(
        `/organizations/${organizationId}/dashboards/${dashboard.id}${start === "empty" ? "?edit=1" : ""}`,
      );
    },
  });
  const ready = value.trim() !== "" && (start !== "device" || (deviceId && metrics.length > 0));

  function onSubmit(event: FormEvent) {
    event.preventDefault();
    if (ready) create.mutate();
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

        {start === "device" && (
          <>
            <div>
              <p className="mb-2 text-sm font-medium">Device</p>
              <DevicePicker
                token={token}
                organizationId={organizationId}
                label="Device to start from"
                single
                value={deviceId ? [deviceId] : []}
                onChange={(ids) => {
                  setDeviceId(ids[0] ?? null);
                  setPicked(null);
                }}
                listClassName="max-h-48"
              />
            </div>
            {deviceId && (
              <div>
                <p className="mb-2 text-sm font-medium">Metrics, one panel each</p>
                <MetricPicker
                  key={deviceId}
                  token={token}
                  organizationId={organizationId}
                  deviceId={deviceId}
                  value={metrics}
                  max={MAX_PANELS}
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
