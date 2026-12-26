import { useEffect, useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowDown, ArrowUp, Pencil, Trash2 } from "lucide-react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";

import {
  deleteDashboard,
  getDashboard,
  getMetricRetention,
  updateDashboard,
  type Dashboard,
  type Panel,
} from "@/api/dashboards";
import { ApiError } from "@/api/http";
import { useAuth } from "@/auth/AuthContext";
import { DashboardRangePicker } from "@/components/dashboards/DashboardRangePicker";
import { PanelEditor } from "@/components/dashboards/PanelEditor";
import { PanelView } from "@/components/dashboards/PanelView";
import { ScopePicker } from "@/components/dashboards/ScopePicker";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Loading } from "@/components/ui/loading";
import { RefreshButton } from "@/components/ui/refresh-button";
import { useRefreshAction } from "@/components/ui/use-refresh-action";
import { keptFor, rangeFromParams, rangeToParams } from "@/lib/dashboardRange";
import {
  defaultScope,
  scopeDefaults,
  scopeFromParams,
  scopeToParams,
  showFromParams,
  type DashboardScope,
} from "@/lib/dashboardScope";
import { MAX_PANELS } from "@/lib/dashboards";
import { canEditRules, canManageDashboards } from "@/lib/permissions";
import { errorText, useOrgRole } from "@/pages/rules/shared";

// How far back the date pickers go while the server has not said how long data is kept.
const KEPT_AT_LEAST = { days: 30, text: "You can go back 30 days." };

const iconClass =
  "inline-flex h-7 w-7 items-center justify-center rounded-md text-muted-foreground hover:bg-secondary hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:pointer-events-none disabled:opacity-40";

function PanelActions({
  name,
  first,
  last,
  onEdit,
  onMove,
  onRemove,
}: {
  name: string;
  first: boolean;
  last: boolean;
  onEdit: () => void;
  onMove: (by: number) => void;
  onRemove: () => void;
}) {
  return (
    <>
      <button
        type="button"
        className={iconClass}
        aria-label={`Move ${name} earlier`}
        title="Move earlier"
        disabled={first}
        onClick={() => onMove(-1)}
      >
        <ArrowUp className="h-4 w-4" aria-hidden />
      </button>
      <button
        type="button"
        className={iconClass}
        aria-label={`Move ${name} later`}
        title="Move later"
        disabled={last}
        onClick={() => onMove(1)}
      >
        <ArrowDown className="h-4 w-4" aria-hidden />
      </button>
      <button
        type="button"
        className={iconClass}
        aria-label={`Edit ${name}`}
        title="Edit"
        onClick={onEdit}
      >
        <Pencil className="h-4 w-4" aria-hidden />
      </button>
      <button
        type="button"
        className={iconClass}
        aria-label={`Remove ${name}`}
        title="Remove"
        onClick={onRemove}
      >
        <Trash2 className="h-4 w-4" aria-hidden />
      </button>
    </>
  );
}

export function DashboardPage() {
  const { organizationId = "", dashboardId = "" } = useParams();
  const { token } = useAuth();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const role = useOrgRole(organizationId);
  const canManage = canManageDashboards(role);
  // Devices and range live in the address, so a link shows someone else the same view.
  const [params, setParams] = useSearchParams();
  const queryKey = ["dashboard", organizationId, dashboardId, token];
  const dashboard = useQuery({
    queryKey,
    queryFn: () => getDashboard(token!, organizationId, dashboardId),
    enabled: Boolean(token && organizationId && dashboardId),
  });
  const retention = useQuery({
    queryKey: ["metric-retention", organizationId, token],
    queryFn: () => getMetricRetention(token!, organizationId),
    enabled: Boolean(token && organizationId),
    staleTime: 3_600_000,
  });
  // The copy being edited, with the version it started from. null: just looking.
  const [draft, setDraft] = useState<Dashboard | null>(null);
  // What the edited dashboard opens on, kept apart while a group is still to be chosen.
  const [draftScope, setDraftScope] = useState<DashboardScope | null>(null);
  const [editing, setEditing] = useState<Panel | "new" | null>(null);
  const saved = dashboard.data;
  const { refreshing, refresh } = useRefreshAction(() =>
    Promise.all([
      queryClient.invalidateQueries({ queryKey: ["panel-data", organizationId] }),
      // Not under someone's edits: they are compared with the version they started from.
      !draft && dashboard.refetch(),
    ]),
  );
  const edit = (dashboard: Dashboard | null) => {
    setDraft(dashboard);
    setDraftScope(null);
  };
  const change = (values: Partial<Dashboard>) =>
    setDraft((current) => current && { ...current, ...values });
  const dirty = Boolean(draft && saved && JSON.stringify(draft) !== JSON.stringify(saved));

  // A new empty dashboard opens ready to edit.
  const startEditing = params.has("edit");
  useEffect(() => {
    if (!startEditing || !saved) return;
    if (canManage) setDraft(saved);
    setParams(
      (current) => {
        const next = new URLSearchParams(current);
        next.delete("edit");
        return next;
      },
      { replace: true },
    );
  }, [startEditing, saved, canManage, setParams]);

  useEffect(() => {
    if (!dirty) return;
    const warn = (event: BeforeUnloadEvent) => event.preventDefault();
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);

  const save = useMutation({
    mutationFn: (edited: Dashboard) =>
      updateDashboard(token!, organizationId, dashboardId, {
        name: edited.name.trim(),
        panels: edited.panels,
        default_device_id: edited.default_device_id,
        default_device_group_id: edited.default_device_group_id,
        default_all_devices: edited.default_all_devices,
        version: edited.version,
      }),
    onSuccess: (stored) => {
      queryClient.setQueryData(queryKey, stored);
      void queryClient.invalidateQueries({ queryKey: ["dashboards", organizationId] });
      edit(null);
    },
  });
  const remove = useMutation({
    mutationFn: () => deleteDashboard(token!, organizationId, dashboardId),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["dashboards", organizationId] });
      navigate(`/organizations/${organizationId}/dashboards`, { replace: true });
    },
  });
  const changedMeanwhile =
    save.error instanceof ApiError && save.error.code === "dashboard_changed";

  function stopEditing() {
    if (dirty && !window.confirm("Leave without saving your changes?")) return;
    save.reset();
    edit(null);
  }

  async function loadNewest() {
    const { data: newest } = await dashboard.refetch();
    if (!newest) return;
    save.reset();
    edit(newest);
  }

  function savePanel(panel: Panel) {
    if (!draft) return;
    const exists = draft.panels.some((p) => p.id === panel.id);
    change({
      panels: exists
        ? draft.panels.map((p) => (p.id === panel.id ? panel : p))
        : [...draft.panels, panel],
    });
    setEditing(null);
  }

  function movePanel(index: number, by: number) {
    if (!draft) return;
    const panels = [...draft.panels];
    const [panel] = panels.splice(index, 1);
    panels.splice(index + by, 0, panel);
    change({ panels });
  }

  const data = draft ?? saved;
  const range = useMemo(() => rangeFromParams(params), [params]);
  const scope = draft
    ? (draftScope ?? defaultScope(draft))
    : (scopeFromParams(params) ?? defaultScope(saved));
  const show = showFromParams(params);
  const followed = data?.panels.some((p) => p.devices.mode === "dashboard") ?? false;
  // From a group to one of its devices, on the same dashboard.
  const deviceLink = (id: string) => `?${scopeToParams(params, { mode: "device", id })}`;

  return (
    <section className="mx-auto max-w-6xl space-y-6">
      <div>
        <Link
          className="text-sm text-link hover:underline"
          to={`/organizations/${organizationId}/dashboards`}
          onClick={(event) => {
            if (dirty && !window.confirm("Leave without saving your changes?")) {
              event.preventDefault();
            }
          }}
        >
          Dashboards
        </Link>
        <div className="mt-1 flex flex-wrap items-center justify-between gap-3">
          {draft ? (
            <Input
              aria-label="Dashboard name"
              className="max-w-md flex-1 text-lg font-semibold"
              maxLength={120}
              value={draft.name}
              onChange={(event) => change({ name: event.target.value })}
            />
          ) : (
            <h1
              className="min-w-0 truncate text-3xl font-semibold tracking-tight"
              title={saved?.name}
            >
              {saved?.name ?? "Dashboard"}
            </h1>
          )}
          <div className="flex flex-wrap items-center gap-2">
            <RefreshButton
              label="Refresh dashboard"
              spinning={refreshing}
              onClick={() => void refresh()}
            />
            <DashboardRangePicker
              value={range}
              kept={retention.data ? keptFor(retention.data, data?.panels ?? []) : KEPT_AT_LEAST}
              onChange={(value) =>
                setParams((current) => rangeToParams(current, value), { replace: true })
              }
            />
            {canManage && saved && !draft && (
              <Button
                type="button"
                variant="secondary"
                disabled={refreshing}
                onClick={() => edit(saved)}
              >
                Edit
              </Button>
            )}
            {draft && (
              <>
                <Button type="button" variant="ghost" onClick={stopEditing}>
                  Cancel
                </Button>
                <Button
                  type="button"
                  disabled={!draft.name.trim() || save.isPending}
                  onClick={() => (dirty ? save.mutate(draft) : edit(null))}
                >
                  Save
                </Button>
              </>
            )}
          </div>
        </div>
      </div>

      {dashboard.isLoading && <Loading label="Loading dashboard…" />}
      {dashboard.isError && (
        <p className="text-sm text-destructive" role="alert">
          {errorText(dashboard.error, "Could not load the dashboard.")}
        </p>
      )}
      {changedMeanwhile ? (
        <div
          role="alert"
          className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-ember bg-card p-4 text-sm"
        >
          <p>
            Someone else saved this dashboard while you were editing, so your changes were not
            saved. Load the newest version, then make your changes again.
          </p>
          <Button type="button" size="sm" variant="secondary" onClick={() => void loadNewest()}>
            Load the newest version
          </Button>
        </div>
      ) : (
        (save.isError || remove.isError) && (
          <p className="text-sm text-destructive" role="alert">
            {errorText(save.error ?? remove.error, "Could not save the dashboard.")}
          </p>
        )
      )}

      {data && token && (
        <>
          {followed && (
            <div className="relative z-10 flex flex-wrap items-start gap-3">
              {draft && <span className="pt-1.5 text-sm text-muted-foreground">Opens on</span>}
              <div className="min-w-0 flex-1">
                <ScopePicker
                  token={token}
                  organizationId={organizationId}
                  label={draft ? "What the dashboard opens on" : "What the dashboard shows"}
                  value={scope}
                  onChange={(next) => {
                    if (draft) {
                      setDraftScope(next);
                      change(scopeDefaults(next));
                    } else {
                      setParams((current) => scopeToParams(current, next), { replace: true });
                    }
                  }}
                  show={show}
                  onShow={(next) =>
                    setParams(
                      (current) => {
                        const changed = new URLSearchParams(current);
                        if (next) changed.set("show", next);
                        else changed.delete("show");
                        return changed;
                      },
                      { replace: true },
                    )
                  }
                />
              </div>
            </div>
          )}
          {data.panels.length === 0 && (
            <div className="rounded-lg border border-border bg-card p-8 text-center text-sm text-muted-foreground shadow-glow">
              <p>This dashboard has no panels yet.</p>
              {canManage && (
                <Button
                  type="button"
                  className="mt-4"
                  onClick={() => {
                    if (!draft) edit(data);
                    setEditing("new");
                  }}
                >
                  Add panel
                </Button>
              )}
            </div>
          )}
          {data.panels.length > 0 && (
            <div className="grid gap-4 lg:grid-cols-2">
              {data.panels.map((panel, index) => (
                <PanelView
                  key={panel.id}
                  token={token}
                  organizationId={organizationId}
                  panel={panel}
                  scope={scope}
                  show={show}
                  deviceLink={draft ? null : deviceLink}
                  range={range}
                  canCreateAlert={canEditRules(role)}
                  actions={
                    draft && (
                      <PanelActions
                        name={panel.title || `panel ${index + 1}`}
                        first={index === 0}
                        last={index === data.panels.length - 1}
                        onEdit={() => setEditing(panel)}
                        onMove={(by) => movePanel(index, by)}
                        onRemove={() =>
                          change({ panels: data.panels.filter((p) => p.id !== panel.id) })
                        }
                      />
                    )
                  }
                />
              ))}
            </div>
          )}
          {draft && (
            <div className="flex flex-wrap items-center justify-between gap-3">
              {draft.panels.length > 0 && (
                <Button
                  type="button"
                  variant="outline"
                  disabled={draft.panels.length >= MAX_PANELS}
                  title={
                    draft.panels.length >= MAX_PANELS ? `${MAX_PANELS} panels at most` : undefined
                  }
                  onClick={() => setEditing("new")}
                >
                  Add panel
                </Button>
              )}
              <Button
                type="button"
                variant="ghost"
                className="text-destructive"
                disabled={remove.isPending}
                onClick={() => {
                  if (
                    window.confirm(`Delete “${saved?.name}” for everyone? This cannot be undone.`)
                  ) {
                    remove.mutate();
                  }
                }}
              >
                Delete dashboard
              </Button>
            </div>
          )}
          {draft && editing && (
            <PanelEditor
              token={token}
              organizationId={organizationId}
              panel={editing === "new" ? undefined : editing}
              scope={scope}
              range={range}
              onSave={savePanel}
              onClose={() => setEditing(null)}
            />
          )}
        </>
      )}
    </section>
  );
}
