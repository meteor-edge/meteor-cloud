import { useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { Link } from "react-router-dom";

import { listDeviceGroups } from "@/api/fleet/deviceGroups";
import { listApplications } from "@/api/fleet/applications";
import { listDeviceTypes } from "@/api/fleet/deviceTypes";
import {
  getChannelCapabilities,
  checkRule,
  listIntegrations,
  type CheckedCondition,
  type CheckedDevice,
  type RuleCheck,
  type Severity,
} from "@/api/rules";
import { useAuth } from "@/auth/AuthContext";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { cn } from "@/lib/utils";

import { KIND_LABEL } from "./channelKinds";
import { ConditionRow, DurationSelect } from "./ConditionRow";
import { DevicePicker } from "./DevicePicker";
import {
  canSetResolve,
  checkRequest,
  durationText,
  emptyForm,
  isPlatformStream,
  newCondition,
  readsAppData,
  suggestedName,
  summary,
  TEMPLATES,
  type Combine,
  type FormCondition,
  type FormScope,
  type MetricMap,
  type RuleForm,
} from "./form";
import type { AppMetrics, MetricOption } from "./MetricPicker";
import { formatNumber, selectClass, useDebounced, useMetrics } from "./shared";

const SCOPES: { type: FormScope["type"]; label: string }[] = [
  { type: "device", label: "Chosen devices" },
  { type: "group", label: "Device group" },
  { type: "device_type", label: "Device type" },
  { type: "organization", label: "All devices" },
];
const TOGETHER: { combine: Combine | undefined; label: string }[] = [
  { combine: undefined, label: "Each on its own" },
  { combine: "average", label: "Their average" },
  { combine: "total", label: "Their total" },
];
const narrowSelect = cn(selectClass, "mt-0 h-9 w-auto min-w-44 max-w-full py-0");

const devicesText = (n: number) => `${n} device${n === 1 ? "" : "s"}`;

/** One choice of a few, all of them visible. */
function Choices<T>({
  label,
  options,
  value,
  onChange,
}: {
  label: string;
  options: { value: T; label: string; disabled?: boolean }[];
  value: T;
  onChange: (value: T) => void;
}) {
  return (
    <div
      role="radiogroup"
      aria-label={label}
      className="inline-flex max-w-full flex-wrap rounded-md border border-border bg-field p-0.5"
    >
      {options.map((option) => (
        <button
          key={option.label}
          type="button"
          role="radio"
          aria-checked={value === option.value}
          disabled={option.disabled}
          onClick={() => onChange(option.value)}
          className={cn(
            "h-8 rounded px-3 text-xs font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
            value === option.value
              ? "bg-primary text-primary-foreground"
              : "text-muted-foreground enabled:hover:bg-[var(--tab-hover)] enabled:hover:text-foreground disabled:opacity-50",
          )}
        >
          {option.label}
        </button>
      ))}
    </div>
  );
}

/** Real values next to the limit, and a way out when the limit makes no sense. */
function ConditionCheck({
  condition,
  checked,
  combine,
  disabled,
  onChange,
}: {
  condition: FormCondition;
  checked: CheckedCondition | undefined;
  combine: Combine | undefined;
  disabled?: boolean;
  onChange: (condition: FormCondition) => void;
}) {
  if (!checked) return null;
  const { lowest, highest, unit } = checked;
  const value = (d: CheckedDevice) => (d.value === null ? "" : formatNumber(d.value, unit));
  const when =
    condition.kind === "aggregate"
      ? `in the last ${durationText(condition.window).replace(/^1 /, "")}`
      : "now";
  return (
    <>
      {highest && lowest && (
        <p className="text-xs text-muted-foreground" data-testid="condition-check">
          {combine && checked.combined !== null && (
            <span className="font-medium text-foreground">
              {`${combine === "total" ? "Total" : "Average"} of ${devicesText(checked.devices)} ${when}: ${formatNumber(checked.combined, unit)}. `}
            </span>
          )}
          {highest.device_id === lowest.device_id
            ? `${highest.device_name}, ${when}: ${value(highest)}`
            : `Highest ${when}: ${highest.device_name}, ${value(highest)}. Lowest: ${lowest.device_name}, ${value(lowest)}.`}
        </p>
      )}
      {checked.checked && !highest && condition.field && (
        <p className="text-xs text-muted-foreground" data-testid="condition-check">
          None of these devices sent this {condition.kind === "aggregate" ? when : "yet"}.
        </p>
      )}
      {checked.running_total && (
        <div role="note" className="mt-2 flex flex-wrap items-center gap-2 text-sm">
          <span>
            This number only counts up, so the alert would open once and never close.{" "}
            {combine
              ? "Compare each device on its own to watch how much it rises."
              : "Watch how much it rises instead."}
          </span>
          {!disabled && !combine && (
            <Button
              type="button"
              size="sm"
              variant="secondary"
              onClick={() =>
                onChange({ ...condition, kind: "aggregate", fn: "delta", window: "1h", value: "" })
              }
            >
              Use the rise in 1 hour
            </Button>
          )}
        </div>
      )}
    </>
  );
}

/** Adds the names and units the check gave. A unit is the metric's own, not that of its rate. */
function withChecked(
  names: MetricMap,
  conditions: FormCondition[],
  checked: CheckedCondition[],
): MetricMap {
  const out = { ...names };
  checked.forEach(({ label, unit }, i) => {
    const { kind, fn, field } = conditions[i] ?? {};
    if (!label || !field) return;
    const over = kind === "aggregate" ? fn : "";
    if (over === "rate") unit = unit.replace(/\/s$/, "");
    if (over === "count") unit = out[field]?.unit ?? ""; // the check gives a number of readings none
    out[field] = { label, unit };
  });
  return out;
}

/** Which devices are over the limits at this moment. */
function DevicesOver({ form, check }: { form: RuleForm; check: RuleCheck }) {
  if (check.alerting === null) return null;
  return (
    <p className="mt-1 text-sm text-muted-foreground" data-testid="live-matches">
      {check.alerting === 0
        ? check.devices_total === 1 || form.scope.combine
          ? "It would not alert right now."
          : `None of ${devicesText(check.devices_total)} would alert right now.`
        : form.scope.combine
          ? `It would alert right now${form.hold ? `, if it lasts ${durationText(form.hold)}` : ""}.`
          : `${check.alerting} of ${devicesText(check.devices_total)} would alert right now${
              form.hold ? `, if it lasts ${durationText(form.hold)}` : ""
            }: ${check.devices
              .slice(0, 5)
              .map((d) => d.device_name)
              .join(", ")}${check.alerting > 5 ? " …" : ""}`}
    </p>
  );
}

export function RuleFormFields({
  organizationId,
  form,
  onChange,
  isNew,
  named,
  onNamed,
  disabled,
}: {
  organizationId: string;
  form: RuleForm;
  onChange: (form: RuleForm) => void;
  isNew: boolean;
  /** The person named it. Until then a new rule is named after its conditions. */
  named: boolean;
  onNamed: () => void;
  disabled?: boolean;
}) {
  const { token } = useAuth();
  const enabled = Boolean(token && organizationId);
  const metrics = useMetrics(organizationId);
  const groups = useQuery({
    queryKey: ["device-groups", organizationId, token],
    queryFn: () => listDeviceGroups(token!, organizationId),
    enabled: enabled && form.scope.type === "group",
  });
  const types = useQuery({
    queryKey: ["device-types", organizationId, token],
    queryFn: () => listDeviceTypes(token!, organizationId),
    enabled: enabled && form.scope.type === "device_type",
  });
  const appSource = readsAppData(form);
  const applications = useQuery({
    queryKey: ["applications", organizationId, token],
    queryFn: () => listApplications(token!, organizationId),
    enabled: enabled && appSource,
  });
  const app = (applications.data ?? []).find((a) => a.id === form.scope.application_id);
  const integrations = useQuery({
    queryKey: ["notification-integrations", organizationId, token],
    queryFn: () => listIntegrations(token!, organizationId),
    enabled,
  });
  const capabilities = useQuery({
    queryKey: ["channel-capabilities", organizationId, token],
    queryFn: () => getChannelCapabilities(token!, organizationId),
    enabled,
  });
  const request = useDebounced(checkRequest(form));
  const check = useQuery({
    queryKey: ["rule-check", organizationId, token, request],
    queryFn: () => checkRule(token!, organizationId, request!),
    enabled: Boolean(enabled && request),
    placeholderData: (previous) => previous,
    refetchInterval: 30_000,
    retry: false,
  });
  // Values of an earlier question must not stand under the one on screen.
  const checked =
    !check.isPlaceholderData && JSON.stringify(request) === JSON.stringify(checkRequest(form))
      ? check.data
      : undefined;
  // Names and units of app metrics: from the list they were picked in, or from the check.
  const [picked, setPicked] = useState<Record<string, MetricOption>>({});
  const known: MetricMap = appSource
    ? withChecked(picked, form.conditions, checked?.conditions ?? [])
    : metrics.byField;
  const apps: AppMetrics | undefined =
    token && (appSource || form.conditions.length === 1)
      ? {
          token,
          organizationId,
          deviceId:
            form.scope.type === "device" && form.scope.device_ids.length === 1
              ? form.scope.device_ids[0]
              : undefined,
          groupId: (form.scope.type === "group" && form.scope.group_id) || undefined,
          ...(form.conditions.length > 1 && {
            only: {
              application_id: form.scope.application_id ?? "",
              streams: form.streams,
            },
          }),
        }
      : undefined;
  // Written as JSON: any app that uses the stream name, or several streams.
  const byName = appSource && (!form.scope.application_id || form.streams.length !== 1);
  const appId = form.scope.application_id;
  // The app's own name once it is known; "" for a rule on the device or on any app.
  const ownApp =
    (appId &&
      (app?.name ??
        form.conditions.map((c) => picked[c.field]?.app).find((a) => a?.application_id === appId)
          ?.name)) ||
    "";
  const appName = ownApp || (appId ? "an app" : "any app");
  const from = appSource
    ? {
        app: appName,
        full: `${appName} · ${form.streams.join(", ")}`,
        reads: { application_id: appId || undefined, streams: form.streams },
      }
    : undefined;
  const whoOf = ({ type, group_id, device_type_id, device_ids }: FormScope) =>
    type === "group"
      ? (groups.data?.find((g) => g.id === group_id)?.name ?? "")
      : type === "device_type"
        ? (types.data?.find((t) => t.id === device_type_id)?.name ?? "")
        : type === "device"
          ? devicesText(device_ids.length)
          : "all devices";
  const who = whoOf(form.scope);
  const goodName = suggestedName(form, known, who, ownApp);
  // The names were made before the metric's, the group's or the app's own name was known.
  const early = [{}, known].some((m) =>
    ["", who].some((w) => ["", ownApp].some((a) => form.name === suggestedName(form, m, w, a))),
  );
  useEffect(() => {
    if (!named && early && form.name !== goodName) onChange({ ...form, name: goodName });
  }, [named, form, early, goodName, onChange]);

  const [moreOpen, setMoreOpen] = useState(false);
  const special = form.resolveValue !== "" || form.description !== "";
  useEffect(() => {
    if (special) setMoreOpen(true); // a setting that is in use is not hidden
  }, [special]);

  function changeCondition(index: number, next: FormCondition, metric?: MetricOption) {
    const source = metric
      ? {
          scope: { ...form.scope, application_id: metric.app?.application_id },
          streams: metric.app ? [metric.app.stream] : form.streams.filter(isPlatformStream),
        }
      : {};
    // With more conditions the list only offers what the rule already reads.
    const only = form.conditions.length === 1;
    const changed: RuleForm = {
      ...form,
      ...(only && source),
      conditions: form.conditions.map((c, i) => (i === index ? next : c)),
    };
    const names = metric ? { ...known, [metric.field]: metric } : known;
    if (metric?.app) setPicked((current) => ({ ...current, [metric.field]: metric }));
    update(changed, names, metric && only ? (metric.app?.name ?? "") : ownApp);
  }

  function update(next: RuleForm, names = known, app = ownApp) {
    const renamed =
      !named &&
      (next.conditions !== form.conditions ||
        next.match !== form.match ||
        next.scope.combine !== form.scope.combine ||
        (next.scope.combine && next.scope !== form.scope));
    onChange(
      renamed ? { ...next, name: suggestedName(next, names, whoOf(next.scope), app) } : next,
    );
  }
  const set = (over: Partial<RuleForm>) => update({ ...form, ...over });
  // Adding up °C over devices says nothing.
  const cannotAdd = (checked?.conditions ?? []).find((c) => c.label && !c.adds_up);
  const several =
    Boolean(form.scope.type) && (form.scope.type !== "device" || form.scope.device_ids.length > 1);
  const count =
    checked && form.scope.labels === undefined ? devicesText(checked.devices_total) : undefined;
  // Kept from the JSON; the form has no field for it.
  const perEvent =
    (form.rest.alerting as { mode?: string } | undefined)?.mode === "per_event" &&
    !form.scope.combine;
  const setScope = (over: Partial<FormScope>) => set({ scope: { ...form.scope, ...over } });
  // A channel that was deleted still shows, so it can be cleared.
  const channels = integrations.data ?? [];
  const gone = form.channels.filter((c) => !channels.some((i) => i.id === c.integration_id));

  return (
    <div className="space-y-6">
      {isNew && !disabled && (
        <div>
          <p className="text-sm font-semibold" id="rule-examples">
            Start from an example
          </p>
          <div role="group" aria-labelledby="rule-examples" className="mt-2 flex flex-wrap gap-2">
            {TEMPLATES.map((t) => (
              <button
                key={t.id}
                type="button"
                title={t.hint}
                className="rounded-full border border-border px-3 py-1 text-sm hover:bg-secondary"
                onClick={() =>
                  onChange(
                    emptyForm({
                      ...t.form,
                      scope: { ...form.scope, application_id: undefined, combine: undefined },
                      channels: form.channels,
                      rest: form.rest,
                    }),
                  )
                }
              >
                {t.label}
              </button>
            ))}
          </div>
        </div>
      )}

      <fieldset className="space-y-2">
        <legend className="text-sm font-semibold">Which devices</legend>
        <div className="flex flex-wrap items-start gap-3">
          <Choices
            label="Which devices"
            value={form.scope.type}
            options={SCOPES.map(({ type, label }) => ({ value: type, label, disabled }))}
            onChange={(type) => setScope({ type })}
          />
          {form.scope.type === "group" && (
            <select
              aria-label="Device group"
              className={narrowSelect}
              value={form.scope.group_id}
              disabled={disabled}
              onChange={(e) => setScope({ group_id: e.target.value })}
            >
              <option value="">Choose a group…</option>
              {(groups.data ?? []).map((g) => (
                <option key={g.id} value={g.id}>
                  {g.name}
                </option>
              ))}
            </select>
          )}
          {form.scope.type === "device_type" && (
            <select
              aria-label="Device type"
              className={narrowSelect}
              value={form.scope.device_type_id}
              disabled={disabled}
              onChange={(e) => setScope({ device_type_id: e.target.value })}
            >
              <option value="">Choose a type…</option>
              {(types.data ?? []).map((t) => (
                <option key={t.id} value={t.id}>
                  {t.name}
                </option>
              ))}
            </select>
          )}
          {form.scope.type === "device" && (
            <div className="min-w-0 max-w-xl flex-1 basis-64">
              <DevicePicker
                organizationId={organizationId}
                label="Devices"
                value={form.scope.device_ids}
                disabled={disabled}
                onChange={(device_ids) => setScope({ device_ids })}
              />
            </div>
          )}
        </div>
        {(several || form.scope.combine) && (
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
            <span className="text-sm">Compare</span>
            <Choices
              label="Compare"
              value={form.scope.combine}
              options={TOGETHER.map(({ combine, label }) => ({
                value: combine,
                label,
                disabled:
                  disabled ||
                  (perEvent && Boolean(combine)) ||
                  (combine === "total" && Boolean(cannotAdd) && form.scope.combine !== "total"),
              }))}
              onChange={(combine) => setScope({ combine })}
            />
          </div>
        )}
        <p className="text-xs text-muted-foreground">
          {!form.scope.type
            ? "Choose first. The metrics below are then those of these devices."
            : form.scope.combine
              ? `One alert for ${count ? `all ${count}` : "all of them"} together, checked every 30 seconds. A new rule starts when all of them have reported, or after 15 minutes. A device that sends nothing for 15 minutes is left out${
                  form.scope.combine === "total" ? ", so the total gets lower" : ""
                }.`
              : `Each device is checked on its own, and the alert names the device.${
                  count ? ` This is ${count} now.` : ""
                }`}
        </p>
        {several && perEvent && (
          <p className="text-xs text-muted-foreground">
            This rule alerts once per event (“per_event” in its JSON), which only works for each
            device on its own.
          </p>
        )}
        {several && cannotAdd && (
          <p className="text-xs text-muted-foreground">
            {form.scope.combine === "total"
              ? `Adding up ${cannotAdd.unit} of several devices says nothing. Use their average.`
              : `No total for ${cannotAdd.label}: adding up ${cannotAdd.unit} says nothing.`}
          </p>
        )}
        {form.scope.labels !== undefined && (
          <p className="text-xs text-muted-foreground">
            Only devices with labels <code>{JSON.stringify(form.scope.labels)}</code> (change in
            JSON).
          </p>
        )}
      </fieldset>

      <fieldset className="space-y-3">
        <legend className="text-sm font-semibold">Alert when</legend>
        {form.conditions.length > 1 && (
          <select
            aria-label="Match"
            className={cn(selectClass, "max-w-64")}
            value={form.match}
            disabled={disabled}
            onChange={(e) => set({ match: e.target.value as RuleForm["match"] })}
          >
            <option value="all">All conditions are true</option>
            <option value="any">Any condition is true</option>
          </select>
        )}
        {form.conditions.map((condition, index) => (
          <ConditionRow
            key={index}
            index={index}
            condition={condition}
            metrics={appSource && form.conditions.length > 1 ? [] : metrics.list}
            apps={apps}
            known={
              known[condition.field] ??
              (appSource ? { label: condition.field, unit: "" } : undefined)
            }
            from={from}
            note={
              form.conditions.length === 1
                ? undefined
                : appSource
                  ? `All conditions of a rule read the same data, here ${from?.full}.`
                  : "All conditions of a rule read the same data. For a metric of an app, remove the other conditions first."
            }
            combined={Boolean(form.scope.combine)}
            disabled={disabled}
            onChange={(next, metric) => changeCondition(index, next, metric)}
            onRemove={
              form.conditions.length > 1
                ? () => set({ conditions: form.conditions.filter((_, i) => i !== index) })
                : undefined
            }
          >
            <ConditionCheck
              condition={condition}
              checked={checked?.conditions[index]}
              combine={form.scope.combine}
              disabled={disabled}
              onChange={(next) => changeCondition(index, next)}
            />
          </ConditionRow>
        ))}
        {!disabled && form.conditions.length < 20 && (
          <Button
            type="button"
            size="sm"
            variant="outline"
            onClick={() =>
              set({
                conditions: [
                  ...form.conditions,
                  appSource
                    ? newCondition({ field: "", value: "" })
                    : newCondition({ field: "memory_percent" }),
                ],
              })
            }
          >
            Add another condition
          </Button>
        )}
        {byName && (
          <p className="text-xs text-muted-foreground">
            This rule reads <code>{form.streams.join(", ")}</code> of {appName}.
            {form.conditions.length === 1 && " Pick a metric above to read one app only."}
          </p>
        )}
        <div className="flex flex-wrap items-center gap-2 text-sm">
          <Label htmlFor="rule-hold" className="mb-0">
            Alert after it lasts
          </Label>
          <div className="w-40">
            <DurationSelect
              id="rule-hold"
              label="Alert after it lasts"
              none="No wait"
              value={form.hold}
              disabled={disabled}
              onChange={(hold) => set({ hold })}
            />
          </div>
        </div>
      </fieldset>

      <fieldset className="space-y-2">
        <legend className="text-sm font-semibold">Then</legend>
        <label className="flex items-center gap-2 text-sm">
          <input
            type="checkbox"
            checked={form.alert !== null}
            disabled={disabled}
            onChange={(e) => set({ alert: e.target.checked ? { type: "alert" } : null })}
          />
          Open an alert, and resolve it when it is over
        </label>
        {[
          ...channels.map((i) => ({
            id: i.id,
            name: i.name,
            kind: KIND_LABEL[i.kind],
            type: i.kind === "webhook" ? "webhook" : "notification",
            note: !i.enabled
              ? "switched off"
              : i.kind === "email" && capabilities.data?.engine && !capabilities.data.email
                ? "this platform has no mail server"
                : "",
          })),
          ...gone.map((c) => ({
            id: c.integration_id,
            name: c.integration_id.slice(0, 8),
            kind: "Deleted channel",
            type: c.type,
            note: "no longer exists",
          })),
        ]
          .filter(
            (i) => integrations.isSuccess || channels.length > 0 || i.kind !== "Deleted channel",
          )
          .map((item) => {
            const channel = form.channels.find((c) => c.integration_id === item.id);
            const update = (on: string[] | null) =>
              set({
                channels: on
                  ? channel
                    ? form.channels.map((c) => (c === channel ? { ...c, on } : c))
                    : [...form.channels, { integration_id: item.id, type: item.type, on }]
                  : form.channels.filter((c) => c !== channel),
              });
            return (
              <div key={item.id} className="flex flex-wrap items-center gap-x-4 gap-y-1 text-sm">
                <label className="flex items-center gap-2">
                  <input
                    type="checkbox"
                    aria-label={`Notify ${item.name}`}
                    checked={Boolean(channel)}
                    disabled={disabled}
                    onChange={(e) => update(e.target.checked ? ["firing", "resolved"] : null)}
                  />
                  Notify <span className="font-medium">{item.name}</span>
                  <span className="text-muted-foreground">
                    {item.kind}
                    {item.note && ` · ${item.note}`}
                  </span>
                </label>
                {channel &&
                  ["firing", "resolved"].map((when) => (
                    <label key={when} className="flex items-center gap-1 text-xs">
                      <input
                        type="checkbox"
                        aria-label={`Notify ${item.name} when ${when}`}
                        checked={channel.on.includes(when)}
                        disabled={disabled}
                        onChange={(e) =>
                          update(
                            e.target.checked
                              ? [...channel.on, when]
                              : channel.on.filter((w) => w !== when),
                          )
                        }
                      />
                      when {when}
                    </label>
                  ))}
              </div>
            );
          })}
        {integrations.isSuccess && channels.length === 0 && (
          <p className="text-sm text-muted-foreground">
            To be notified,{" "}
            <Link className="underline" to={`/organizations/${organizationId}/channels`}>
              add an email, Telegram, Slack or webhook channel
            </Link>
            .
          </p>
        )}
        {form.otherActions.length > 0 && (
          <p className="text-xs text-muted-foreground">
            Also: {form.otherActions.map((a) => String(a.type)).join(", ")} (change in JSON).
          </p>
        )}
      </fieldset>

      <div className="grid gap-3 md:grid-cols-3">
        <div>
          <Label htmlFor="rule-name">Name</Label>
          <Input
            id="rule-name"
            className="mt-1"
            value={form.name}
            maxLength={200}
            disabled={disabled}
            onChange={(e) => {
              onNamed();
              set({ name: e.target.value });
            }}
          />
        </div>
        <div>
          <Label htmlFor="rule-severity">Severity</Label>
          <select
            id="rule-severity"
            className={selectClass}
            value={form.severity}
            disabled={disabled}
            onChange={(e) => set({ severity: e.target.value as Severity })}
          >
            <option value="critical">Critical</option>
            <option value="warning">Warning</option>
            <option value="info">Info</option>
          </select>
        </div>
      </div>

      <details
        className="text-sm"
        open={moreOpen}
        onToggle={(e) => setMoreOpen(e.currentTarget.open)}
      >
        <summary className="cursor-pointer text-muted-foreground">
          More options (when it closes, wait before the next alert, description)
        </summary>
        <div className="mt-3 grid gap-3 md:grid-cols-3">
          {canSetResolve(form) && (
            <div>
              <Label htmlFor="rule-resolve">
                Close the alert when it is{" "}
                {["gt", "gte"].includes(form.conditions[0].operator) ? "below" : "above"}
              </Label>
              <Input
                id="rule-resolve"
                className="mt-1"
                type="number"
                step="any"
                placeholder="The same limit"
                value={form.resolveValue}
                disabled={disabled}
                onChange={(e) => set({ resolveValue: e.target.value })}
              />
            </div>
          )}
          <div>
            <Label htmlFor="rule-cooldown">Wait before the next alert</Label>
            <div className="mt-1">
              <DurationSelect
                id="rule-cooldown"
                label="Wait before the next alert"
                none="Do not wait"
                value={form.cooldown}
                disabled={disabled}
                onChange={(cooldown) => set({ cooldown })}
              />
            </div>
          </div>
          <div>
            <Label htmlFor="rule-description">Description</Label>
            <Input
              id="rule-description"
              className="mt-1"
              placeholder="Optional"
              value={form.description}
              maxLength={2000}
              disabled={disabled}
              onChange={(e) => set({ description: e.target.value })}
            />
          </div>
        </div>
      </details>

      <div className="rounded-md border border-border bg-secondary p-3">
        <p className="text-sm font-medium" data-testid="rule-summary">
          {summary(form, known, who, ownApp)}
        </p>
        {checked && <DevicesOver form={form} check={checked} />}
      </div>
    </div>
  );
}
