import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useParams } from "react-router-dom";

import { listApplications } from "@/api/fleet/applications";
import {
  createDestination,
  createExport,
  deleteDestination,
  deleteExport,
  exportAction,
  getExportCapabilities,
  listDestinations,
  listExports,
  reexport,
  retestDestination,
  testConnection,
  type ConnectionTestResult,
  type DataExport,
  type Destination,
  type DestinationConnection,
  type ExportFormat,
  type ExportSchedule,
  type ExportState,
} from "@/api/exports";
import { useAuth } from "@/auth/AuthContext";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Loading } from "@/components/ui/loading";
import { canManageExports } from "@/lib/permissions";
import { cardClass, errorText, selectClass, useOrgRole } from "@/pages/rules/shared";

import { parseColumns } from "./exportColumns";

const STATE_CLASS: Record<ExportState, string> = {
  draft: "border-border text-muted-foreground",
  active: "border-emerald-500/40 text-emerald-600",
  paused: "border-border text-muted-foreground",
  failing: "border-destructive/40 text-destructive",
};

function formatBytes(n: number): string {
  const units = ["B", "KB", "MB", "GB", "TB"];
  let value = n;
  let unit = 0;
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024;
    unit++;
  }
  return `${unit === 0 ? value : value.toFixed(1)} ${units[unit]}`;
}

function formatTime(value: string | null): string {
  return value ? new Date(value).toLocaleString() : "nothing yet";
}

function bucketLabel(d: Destination): string {
  return `${d.bucket}${d.prefix ? `/${d.prefix}` : ""} · ${d.endpoint_url}`;
}

/** Owners and admins export app data to their own bucket as Parquet files. */
export function DataExportPage() {
  const { organizationId = "" } = useParams();
  const { token } = useAuth();
  const queryClient = useQueryClient();
  const canManage = canManageExports(useOrgRole(organizationId));
  const enabled = Boolean(token && organizationId);
  const capabilities = useQuery({
    queryKey: ["export-capabilities", organizationId, token],
    queryFn: () => getExportCapabilities(token!, organizationId),
    enabled,
  });
  const destinations = useQuery({
    queryKey: ["export-destinations", organizationId, token],
    queryFn: () => listDestinations(token!, organizationId),
    enabled,
  });
  const exports = useQuery({
    queryKey: ["exports", organizationId, token],
    queryFn: () => listExports(token!, organizationId),
    enabled,
    refetchInterval: 30_000,
  });
  const refresh = () => {
    void queryClient.invalidateQueries({ queryKey: ["export-destinations", organizationId] });
    void queryClient.invalidateQueries({ queryKey: ["exports", organizationId] });
  };
  // Unknown (loading or failed) counts as unavailable: nothing to switch on that would answer 503.
  const available = capabilities.data?.available === true;
  const error = destinations.error ?? exports.error ?? capabilities.error;
  const byId = Object.fromEntries((destinations.data ?? []).map((d) => [d.id, d]));

  return (
    <section className="mx-auto max-w-6xl space-y-6">
      <div className="flex items-start justify-between gap-3">
        <div>
          <h1 className="text-3xl font-semibold tracking-tight">Data export</h1>
          <p className="mt-2 max-w-2xl text-muted-foreground">
            Add your S3 bucket and MeteorCloud copies what your applications send there every hour
            as Parquet files. Analysts and data scientists read them with any warehouse or query
            engine. Files in the bucket are yours: deleting an export leaves them there.
          </p>
        </div>
        <Button variant="secondary" asChild>
          <Link to={`/organizations/${organizationId}/settings`}>Back</Link>
        </Button>
      </div>
      {capabilities.isSuccess && !available && (
        <p className="text-sm text-amber-600" role="status">
          This installation does not run the export worker yet, so exports can be saved but not
          switched on. Ask your operator to enable data exports.
        </p>
      )}
      {error && (
        <p className="text-sm text-destructive" role="alert">
          {errorText(error, "Could not load data exports.")}
        </p>
      )}

      <div className="space-y-3">
        <h2 className="text-lg font-semibold">Exports</h2>
        <ul className={`divide-y divide-border text-sm ${cardClass}`}>
          {(exports.data ?? []).map((item) => (
            <ExportRow
              key={item.id}
              item={item}
              destination={byId[item.destination_id]}
              canManage={canManage}
              available={available}
              organizationId={organizationId}
              token={token}
              onChanged={refresh}
            />
          ))}
          {exports.isLoading && (
            <li className="py-2">
              <Loading size="sm" label="Loading exports…" />
            </li>
          )}
          {exports.data?.length === 0 && (
            <li className="py-2 text-muted-foreground">No exports yet.</li>
          )}
        </ul>
      </div>

      <div className="space-y-3">
        <h2 className="text-lg font-semibold">Buckets</h2>
        <ul className={`divide-y divide-border text-sm ${cardClass}`}>
          {(destinations.data ?? []).map((d) => (
            <DestinationRow
              key={d.id}
              destination={d}
              canManage={canManage}
              organizationId={organizationId}
              token={token}
              onChanged={refresh}
            />
          ))}
          {destinations.isLoading && (
            <li className="py-2">
              <Loading size="sm" label="Loading buckets…" />
            </li>
          )}
          {destinations.data?.length === 0 && (
            <li className="py-2 text-muted-foreground">No buckets yet. Add one below.</li>
          )}
        </ul>
      </div>

      {canManage && (
        <>
          <DestinationForm
            organizationId={organizationId}
            token={token}
            available={available}
            onDone={refresh}
          />
          {(destinations.data?.length ?? 0) > 0 && (
            <ExportForm
              organizationId={organizationId}
              token={token}
              destinations={destinations.data ?? []}
              available={available}
              onDone={refresh}
            />
          )}
        </>
      )}
    </section>
  );
}

function ExportRow({
  item,
  destination,
  canManage,
  available,
  organizationId,
  token,
  onChanged,
}: {
  item: DataExport;
  destination: Destination | undefined;
  canManage: boolean;
  available: boolean;
  organizationId: string;
  token: string | null;
  onChanged: () => void;
}) {
  const [from, setFrom] = useState("");
  const action = useMutation({
    mutationFn: (kind: "activate" | "pause") => exportAction(token!, organizationId, item.id, kind),
    onSuccess: onChanged,
  });
  const remove = useMutation({
    mutationFn: () => deleteExport(token!, organizationId, item.id),
    onSuccess: onChanged,
  });
  const again = useMutation({
    mutationFn: () => reexport(token!, organizationId, item.id, new Date(from).toISOString()),
    onSuccess: () => {
      setFrom("");
      onChanged();
    },
  });
  const failed = action.error ?? remove.error ?? again.error;
  const running = item.state === "active" || item.state === "failing";
  return (
    <li className="space-y-2 py-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="min-w-0">
          <span className="font-medium">{item.name}</span>{" "}
          <span className={`rounded-full border px-2 py-0.5 text-xs ${STATE_CLASS[item.state]}`}>
            {item.state}
          </span>{" "}
          <span className="text-xs text-muted-foreground">
            {item.schedule} · {item.format === "csv" ? "CSV" : "Parquet"}
          </span>
          <div className="text-muted-foreground">
            To {destination ? destination.name : "a deleted bucket"} ·{" "}
            {item.application_ids.length === 0
              ? "all applications"
              : `${item.application_ids.length} application(s)`}{" "}
            · {item.streams.length === 0 ? "all streams" : item.streams.join(", ")}
            {item.columns.length > 0 &&
              ` · ${item.columns.length} typed column(s)` +
                (item.columns.some((c) => c.hash) ? ", some hashed" : "")}
            {!item.include_data && " · without the raw payload"}
          </div>
          <div className="text-muted-foreground">
            Exported until {formatTime(item.exported_until)} · {item.rows_total.toLocaleString()}{" "}
            rows · {item.files_total.toLocaleString()} files · {formatBytes(item.bytes_total)}
          </div>
          {item.last_error && item.state !== "active" && (
            <div className="text-destructive" role="status">
              {item.last_error}
            </div>
          )}
        </div>
        {canManage && (
          <span className="flex flex-wrap gap-2">
            {running ? (
              <Button size="sm" variant="outline" onClick={() => action.mutate("pause")}>
                Pause
              </Button>
            ) : (
              <Button
                size="sm"
                variant="outline"
                disabled={!available || action.isPending}
                onClick={() => action.mutate("activate")}
              >
                Switch on
              </Button>
            )}
            <Button
              size="sm"
              variant="ghost"
              onClick={() => {
                if (window.confirm(`Delete ${item.name}? Files already in the bucket stay there.`))
                  remove.mutate();
              }}
            >
              Delete
            </Button>
          </span>
        )}
      </div>
      {canManage && item.exported_until && (
        <form
          className="flex flex-wrap items-end gap-2"
          onSubmit={(event) => {
            event.preventDefault();
            if (from) again.mutate();
          }}
        >
          <div>
            <Label htmlFor={`reexport-${item.id}`} className="text-xs">
              Export again from
            </Label>
            <Input
              id={`reexport-${item.id}`}
              type="datetime-local"
              className="mt-1 h-9"
              value={from}
              onChange={(e) => setFrom(e.target.value)}
            />
          </div>
          <Button size="sm" variant="outline" type="submit" disabled={!from || again.isPending}>
            Re-export
          </Button>
        </form>
      )}
      {failed && (
        <p className="text-destructive" role="alert">
          {errorText(failed, "That did not work.")}
        </p>
      )}
    </li>
  );
}

function DestinationRow({
  destination,
  canManage,
  organizationId,
  token,
  onChanged,
}: {
  destination: Destination;
  canManage: boolean;
  organizationId: string;
  token: string | null;
  onChanged: () => void;
}) {
  const test = useMutation({
    mutationFn: () => retestDestination(token!, organizationId, destination.id),
    onSuccess: onChanged,
  });
  const remove = useMutation({
    mutationFn: () => deleteDestination(token!, organizationId, destination.id),
    onSuccess: onChanged,
  });
  const failed = test.error ?? remove.error;
  return (
    <li className="flex flex-wrap items-center justify-between gap-2 py-3">
      <div className="min-w-0">
        <span className="font-medium">{destination.name}</span>
        <div className="break-all text-muted-foreground">{bucketLabel(destination)}</div>
        {destination.last_test_ok === false ? (
          <div className="text-destructive" role="status">
            Last test failed: {destination.last_test_error}
          </div>
        ) : (
          destination.last_tested_at && (
            <div className="text-emerald-600">
              Connection works (tested {formatTime(destination.last_tested_at)})
            </div>
          )
        )}
        {failed && (
          <div className="text-destructive" role="alert">
            {errorText(failed, "That did not work.")}
          </div>
        )}
      </div>
      {canManage && (
        <span className="flex flex-wrap gap-2">
          <Button
            size="sm"
            variant="outline"
            disabled={test.isPending}
            aria-label={`Test ${destination.name}`}
            onClick={() => test.mutate()}
          >
            Test
          </Button>
          <Button
            size="sm"
            variant="ghost"
            onClick={() => {
              if (
                window.confirm(
                  `Delete ${destination.name}? A bucket an export uses cannot be deleted.`,
                )
              )
                remove.mutate();
            }}
          >
            Delete
          </Button>
        </span>
      )}
    </li>
  );
}

const emptyConnection: DestinationConnection = {
  endpoint_url: "",
  region: "us-east-1",
  bucket: "",
  prefix: "meteorcloud",
  path_style: false,
  access_key_id: "",
  secret_access_key: "",
};

function awsS3Endpoint(region: string): string {
  return `https://s3.${region.trim() || "us-east-1"}.amazonaws.com`;
}

function DestinationForm({
  organizationId,
  token,
  available,
  onDone,
}: {
  organizationId: string;
  token: string | null;
  available: boolean;
  onDone: () => void;
}) {
  const [store, setStore] = useState<"aws" | "other">("aws");
  const [conn, setConn] = useState<DestinationConnection>(emptyConnection);
  const [result, setResult] = useState<ConnectionTestResult | null>(null);
  const set = (patch: Partial<DestinationConnection>) => {
    setConn((c) => ({ ...c, ...patch }));
    setResult(null);
  };
  const body = (): DestinationConnection => {
    const region = conn.region.trim() || "us-east-1";
    return {
      ...conn,
      endpoint_url: store === "aws" ? awsS3Endpoint(region) : conn.endpoint_url.trim(),
      bucket: conn.bucket.trim(),
      prefix: conn.prefix.trim(),
      region,
      path_style: store === "aws" ? false : conn.path_style,
      access_key_id: conn.access_key_id.trim(),
    };
  };
  const test = useMutation({
    mutationFn: () => testConnection(token!, organizationId, body()),
    onSuccess: setResult,
  });
  const save = useMutation({
    mutationFn: async () => {
      const destination = await createDestination(token!, organizationId, {
        ...body(),
        name: conn.bucket.trim(),
      });
      await createExport(token!, organizationId, {
        name: `${destination.bucket}-hourly`.slice(0, 120),
        destination_id: destination.id,
        application_ids: [],
        streams: [],
        schedule: "hourly",
        format: "parquet",
        columns: [],
        include_data: true,
        activate: true,
      });
      return destination;
    },
    onSuccess: () => {
      setConn(emptyConnection);
      setStore("aws");
      setResult(null);
      onDone();
    },
  });
  const failed = test.error ?? save.error;
  const field = (id: string, label: string, key: keyof DestinationConnection, extra = {}) => (
    <div>
      <Label htmlFor={id}>{label}</Label>
      <Input
        id={id}
        className="mt-1"
        value={conn[key] as string}
        onChange={(e) => set({ [key]: e.target.value })}
        {...extra}
      />
    </div>
  );
  return (
    <form
      className={`space-y-4 ${cardClass}`}
      onSubmit={(event) => {
        event.preventDefault();
        save.mutate();
      }}
    >
      <h2 className="text-lg font-semibold">Add a bucket</h2>
      <p className="text-sm text-muted-foreground">
        Saving a bucket starts an hourly Parquet export of every application stream. Use keys that
        may only write to this bucket and prefix. MeteorCloud writes and deletes a small check file
        before it saves; the secret key is stored encrypted and never shown again. The endpoint must
        use HTTPS.
      </p>
      <div className="grid gap-3 md:grid-cols-2">
        <div>
          <Label htmlFor="dest-store">Storage</Label>
          <select
            id="dest-store"
            className={selectClass}
            value={store}
            onChange={(e) => {
              const next = e.target.value as "aws" | "other";
              setStore(next);
              set({
                path_style: next === "other",
                endpoint_url: next === "aws" ? "" : conn.endpoint_url,
              });
            }}
          >
            <option value="aws">Amazon S3</option>
            <option value="other">Other S3-compatible store</option>
          </select>
        </div>
        {field("dest-bucket", "Bucket", "bucket", { required: true })}
        {field("dest-region", "Region", "region", { required: true, placeholder: "eu-central-1" })}
        {store === "other" &&
          field("dest-endpoint", "Endpoint URL", "endpoint_url", {
            required: true,
            placeholder: "https://s3.example.com",
          })}
        {field("dest-prefix", "Prefix (optional)", "prefix", { placeholder: "meteorcloud" })}
        {field("dest-key-id", "Access key ID", "access_key_id", {
          required: true,
          autoComplete: "off",
        })}
        {field("dest-secret", "Secret access key", "secret_access_key", {
          required: true,
          type: "password",
          autoComplete: "new-password",
        })}
        {store === "other" && (
          <label className="flex items-center gap-2 self-end text-sm">
            <input
              type="checkbox"
              checked={conn.path_style}
              onChange={(e) => set({ path_style: e.target.checked })}
            />
            Path-style addressing (MinIO, Ceph and most self-hosted stores)
          </label>
        )}
      </div>
      {result && (
        <p
          role="status"
          className={result.ok ? "text-sm text-emerald-600" : "text-sm text-destructive"}
        >
          {result.ok ? "Connection works." : `Connection failed: ${result.error ?? ""}`}
        </p>
      )}
      {failed && (
        <p className="text-sm text-destructive" role="alert">
          {errorText(failed, "Could not save the bucket.")}
        </p>
      )}
      <div className="flex gap-2">
        <Button
          type="button"
          variant="outline"
          disabled={!available || test.isPending}
          onClick={() => test.mutate()}
        >
          Test connection
        </Button>
        <Button type="submit" disabled={!available || save.isPending}>
          Save bucket
        </Button>
      </div>
    </form>
  );
}

function ExportForm({
  organizationId,
  token,
  destinations,
  available,
  onDone,
}: {
  organizationId: string;
  token: string | null;
  destinations: Destination[];
  available: boolean;
  onDone: () => void;
}) {
  const [name, setName] = useState("");
  const [destinationId, setDestinationId] = useState(destinations[0]?.id ?? "");
  const [schedule, setSchedule] = useState<ExportSchedule>("hourly");
  const [format, setFormat] = useState<ExportFormat>("parquet");
  const [apps, setApps] = useState<string[]>([]);
  const [streams, setStreams] = useState("");
  const [startAt, setStartAt] = useState("");
  const [activate, setActivate] = useState(true);
  const [columnText, setColumnText] = useState("");
  const [includeData, setIncludeData] = useState(true);
  const parsed = parseColumns(columnText);
  const hashWithPayload = includeData && parsed.columns.some((c) => c.hash);
  // A bucket deleted meanwhile falls back to the first one left.
  const chosen = destinations.some((d) => d.id === destinationId)
    ? destinationId
    : (destinations[0]?.id ?? "");
  const applications = useQuery({
    queryKey: ["applications", organizationId, token],
    queryFn: () => listApplications(token!, organizationId),
    enabled: Boolean(token && organizationId),
  });
  const save = useMutation({
    mutationFn: () =>
      createExport(token!, organizationId, {
        name: name.trim(),
        destination_id: chosen,
        application_ids: apps,
        streams: streams.split(/[\s,]+/).filter(Boolean),
        schedule,
        format,
        columns: parsed.columns,
        include_data: includeData,
        ...(startAt ? { start_at: new Date(startAt).toISOString() } : {}),
        activate: activate && available,
      }),
    onSuccess: () => {
      setName("");
      setApps([]);
      setStreams("");
      setStartAt("");
      setColumnText("");
      setIncludeData(true);
      onDone();
    },
  });
  return (
    <form
      className={`space-y-4 ${cardClass}`}
      onSubmit={(event) => {
        event.preventDefault();
        save.mutate();
      }}
    >
      <h2 className="text-lg font-semibold">Custom export</h2>
      <p className="text-sm text-muted-foreground">
        Optional. Saving a bucket already starts an hourly Parquet export of every stream. Use this
        for CSV, a daily schedule, or a subset of applications and streams.
      </p>
      <div className="grid gap-3 md:grid-cols-2">
        <div>
          <Label htmlFor="export-name">Export name</Label>
          <Input
            id="export-name"
            className="mt-1"
            value={name}
            required
            onChange={(e) => setName(e.target.value)}
          />
        </div>
        <div>
          <Label htmlFor="export-destination">Send to</Label>
          <select
            id="export-destination"
            className={selectClass}
            value={chosen}
            onChange={(e) => setDestinationId(e.target.value)}
          >
            {destinations.map((d) => (
              <option key={d.id} value={d.id}>
                {d.name}
              </option>
            ))}
          </select>
        </div>
        <div>
          <Label htmlFor="export-schedule">How often</Label>
          <select
            id="export-schedule"
            className={selectClass}
            value={schedule}
            onChange={(e) => setSchedule(e.target.value as ExportSchedule)}
          >
            <option value="hourly">Every hour (about 15 minutes after it ends)</option>
            <option value="daily">Every day (UTC)</option>
          </select>
        </div>
        <div>
          <Label htmlFor="export-format">File format</Label>
          <select
            id="export-format"
            className={selectClass}
            value={format}
            onChange={(e) => setFormat(e.target.value as ExportFormat)}
          >
            <option value="parquet">Parquet (typed, smaller; for warehouses)</option>
            <option value="csv">CSV, gzipped (spreadsheets and simple tools)</option>
          </select>
          <p className="mt-1 text-xs text-muted-foreground">
            Fixed once the export is switched on. CSV has no column types, and a spreadsheet runs
            device text starting with = as a formula.
          </p>
        </div>
        <div>
          <Label htmlFor="export-start">Start from (optional)</Label>
          <Input
            id="export-start"
            type="datetime-local"
            className="mt-1"
            value={startAt}
            onChange={(e) => setStartAt(e.target.value)}
          />
          <p className="mt-1 text-xs text-muted-foreground">
            Empty: from now. A past time also exports what is still stored.
          </p>
        </div>
        <div>
          <Label htmlFor="export-streams">Streams (optional)</Label>
          <Input
            id="export-streams"
            className="mt-1"
            placeholder="sensors.** jobs.done"
            value={streams}
            onChange={(e) => setStreams(e.target.value)}
          />
          <p className="mt-1 text-xs text-muted-foreground">Empty: every stream.</p>
        </div>
        <fieldset>
          <legend className="text-sm font-medium">Applications</legend>
          <p className="text-xs text-muted-foreground">None ticked: every application.</p>
          <div className="mt-1 max-h-40 space-y-1 overflow-auto">
            {(applications.data ?? []).map((app) => (
              <label key={app.id} className="flex items-center gap-2 text-sm">
                <input
                  type="checkbox"
                  checked={apps.includes(app.id)}
                  onChange={(e) =>
                    setApps((all) =>
                      e.target.checked ? [...all, app.id] : all.filter((id) => id !== app.id),
                    )
                  }
                />
                {app.name}
              </label>
            ))}
          </div>
        </fieldset>
      </div>
      <div>
        <Label htmlFor="export-columns">Typed columns (optional)</Label>
        <textarea
          id="export-columns"
          className="mt-1 block min-h-20 w-full rounded-md border border-input bg-background px-3 py-2 font-mono text-sm"
          placeholder={"temp temp float64\nemail user.email string hash"}
          value={columnText}
          onChange={(e) => setColumnText(e.target.value)}
        />
        <p className="mt-1 text-xs text-muted-foreground">
          One per line: column name, field path in the payload, type (string, int64, float64, bool,
          timestamp) and <code>hash</code> to write a salted SHA-256 instead of the value. Each
          becomes a column <code>data_&lt;name&gt;</code>; missing or mistyped values are empty.
        </p>
        {parsed.error && (
          <p className="mt-1 text-xs text-destructive" role="alert">
            {parsed.error}
          </p>
        )}
      </div>
      <label className="flex items-center gap-2 text-sm">
        <input
          type="checkbox"
          checked={includeData}
          onChange={(e) => setIncludeData(e.target.checked)}
        />
        Include the whole payload as JSON (the <code>data</code> column). Turn this off so hashed or
        unlisted personal data does not leave.
      </label>
      {hashWithPayload && (
        <p className="text-sm text-destructive" role="alert">
          Hashed columns need the whole payload turned off: it would still hold the values.
        </p>
      )}
      <label className="flex items-center gap-2 text-sm">
        <input
          type="checkbox"
          checked={activate && available}
          disabled={!available}
          onChange={(e) => setActivate(e.target.checked)}
        />
        Switch it on now
      </label>
      {save.error && (
        <p className="text-sm text-destructive" role="alert">
          {errorText(save.error, "Could not create the export.")}
        </p>
      )}
      <Button
        type="submit"
        disabled={save.isPending || !chosen || Boolean(parsed.error) || hashWithPayload}
      >
        Create export
      </Button>
    </form>
  );
}
