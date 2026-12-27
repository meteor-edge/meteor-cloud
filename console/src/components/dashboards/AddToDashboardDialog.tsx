import { useState, type FormEvent } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";

import {
  createDashboard,
  getDashboard,
  listDashboards,
  updateDashboard,
  type MetricRef,
} from "@/api/dashboards";
import { ApiError } from "@/api/http";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Loading } from "@/components/ui/loading";
import { MAX_PANELS, panelsFor } from "@/lib/dashboards";
import { cn } from "@/lib/utils";
import { errorText } from "@/pages/rules/shared";

const NEW = "new";

/** Puts one metric on a dashboard, as a panel that follows the device chosen there. */
export function AddToDashboardDialog({
  token,
  organizationId,
  deviceId,
  metric,
  label,
  onClose,
}: {
  token: string;
  organizationId: string;
  /** The device the person is looking at: the link afterwards opens it. */
  deviceId: string;
  metric: MetricRef;
  label: string;
  onClose: () => void;
}) {
  const queryClient = useQueryClient();
  const [choice, setChoice] = useState<string | null>(null);
  const [name, setName] = useState("");
  const [filter, setFilter] = useState("");
  // Made once: a second try after a lost answer finds this panel if it was saved after all.
  const [panels] = useState(() => panelsFor([metric]));
  const dashboards = useQuery({
    queryKey: ["dashboards", organizationId, token],
    queryFn: () => listDashboards(token, organizationId),
  });
  const rows = dashboards.data ?? [];
  const shown = rows.filter((row) => row.name.toLowerCase().includes(filter.trim().toLowerCase()));
  const target = choice ?? (dashboards.data && rows.length === 0 ? NEW : "");

  const add = useMutation({
    // Offline it fails at once instead of waiting: the dialog cannot be closed meanwhile.
    networkMode: "always",
    mutationFn: async () => {
      if (target === NEW) {
        return createDashboard(token, organizationId, {
          name: name.trim(),
          panels,
          default_device_id: deviceId,
          default_device_group_id: null,
          default_all_devices: false,
        });
      }
      const append = async () => {
        const current = await getDashboard(token, organizationId, target);
        if (current.panels.some((panel) => panel.id === panels[0].id)) return current;
        return updateDashboard(token, organizationId, target, {
          name: current.name,
          panels: [...current.panels, ...panels],
          default_device_id: current.default_device_id,
          default_device_group_id: current.default_device_group_id,
          default_all_devices: current.default_all_devices,
          version: current.version,
        });
      };
      try {
        return await append();
      } catch (error) {
        // Saved by someone else in between: adding to their version loses nothing.
        if (error instanceof ApiError && error.code === "dashboard_changed") return append();
        throw error;
      }
    },
    // Also after an error: the answer may be what got lost, not the new dashboard.
    onSettled: () => {
      void queryClient.invalidateQueries({ queryKey: ["dashboards", organizationId] });
      void queryClient.invalidateQueries({ queryKey: ["dashboard", organizationId] });
    },
  });

  function onSubmit(event: FormEvent) {
    event.preventDefault();
    if (ready) add.mutate();
  }
  const ready = target === NEW ? name.trim() !== "" : target !== "";

  // Not while it saves: closed, it would go on without showing how it ended.
  const close = () => {
    if (!add.isPending) onClose();
  };
  const metricName = (
    <span className="block truncate" title={label}>
      {label}
    </span>
  );

  if (add.data) {
    return (
      <Dialog title="Added to dashboard" description={metricName} onClose={onClose}>
        <p className="truncate text-sm" title={add.data.name}>
          Now on <span className="font-medium">{add.data.name}</span>
        </p>
        <div className="mt-5 flex justify-end gap-2">
          <Button type="button" variant="secondary" onClick={onClose}>
            Stay here
          </Button>
          <Button asChild>
            <Link
              to={`/organizations/${organizationId}/dashboards/${add.data.id}?device=${deviceId}`}
            >
              Open dashboard
            </Link>
          </Button>
        </div>
      </Dialog>
    );
  }

  return (
    <Dialog title="Add to a dashboard" description={metricName} onClose={close}>
      <form className="space-y-4" onSubmit={onSubmit}>
        {dashboards.isLoading && <Loading size="sm" />}
        {rows.length > 8 && (
          <Input
            type="search"
            aria-label="Search dashboards"
            placeholder="Search dashboards"
            value={filter}
            onChange={(event) => setFilter(event.target.value)}
          />
        )}
        {rows.length > 0 && (
          <div
            role="radiogroup"
            aria-label="Dashboard"
            className="max-h-56 overflow-y-auto rounded-md border border-border"
          >
            {shown
              .map((r) => ({ ...r, full: r.panel_count >= MAX_PANELS }))
              .map((row) => (
                <label
                  key={row.id}
                  className={cn(
                    "flex cursor-pointer items-center gap-3 px-3 py-2 text-sm hover:bg-secondary",
                    target === row.id && "bg-primary/10",
                    row.full && "cursor-not-allowed opacity-50",
                  )}
                  title={
                    row.full ? `It has ${MAX_PANELS} panels, the most there can be` : undefined
                  }
                >
                  <input
                    type="radio"
                    name="dashboard"
                    disabled={row.full}
                    checked={target === row.id}
                    onChange={() => setChoice(row.id)}
                  />
                  <span className="min-w-0 flex-1 truncate" title={row.name}>
                    {row.name}
                  </span>
                  <span className="shrink-0 text-xs text-muted-foreground">
                    {row.panel_count} {row.panel_count === 1 ? "panel" : "panels"}
                  </span>
                </label>
              ))}
            <label
              className={cn(
                "flex cursor-pointer items-center gap-3 border-t border-border px-3 py-2 text-sm hover:bg-secondary",
                target === NEW && "bg-primary/10",
              )}
            >
              <input
                type="radio"
                name="dashboard"
                checked={target === NEW}
                onChange={() => setChoice(NEW)}
              />
              A new dashboard
            </label>
          </div>
        )}
        {target === NEW && (
          <div>
            <Label htmlFor="add-dashboard-name">Name of the new dashboard</Label>
            <Input
              id="add-dashboard-name"
              maxLength={120}
              value={name}
              placeholder="For example Press line 2"
              onChange={(event) => setName(event.target.value)}
            />
          </div>
        )}
        {(add.isError || dashboards.isError) && (
          <p className="text-sm text-destructive" role="alert">
            {errorText(add.error ?? dashboards.error, "Could not add the panel.")}
          </p>
        )}
        <div className="flex justify-end gap-2">
          <Button type="button" variant="secondary" disabled={add.isPending} onClick={close}>
            Cancel
          </Button>
          <Button type="submit" disabled={!ready || add.isPending}>
            {add.isPending ? "Adding…" : "Add"}
          </Button>
        </div>
      </form>
    </Dialog>
  );
}
