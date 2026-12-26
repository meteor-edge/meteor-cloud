import { useEffect, useId, useRef, useState, type FormEvent } from "react";
import { Download, Loader2 } from "lucide-react";

import { downloadDeviceAppTelemetryCsv, type AppStream } from "@/api/fleet/appTelemetry";
import type { TelemetryRange } from "@/api/fleet/telemetry";
import { ApiError } from "@/api/http";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { toLocalInput } from "@/lib/localDateTime";
import { cn } from "@/lib/utils";

const HOUR = 3_600_000;
const RANGE_MS: Record<TelemetryRange, number> = {
  "1h": HOUR,
  "6h": 6 * HOUR,
  "24h": 24 * HOUR,
  "7d": 7 * 24 * HOUR,
  "30d": 30 * 24 * HOUR,
};
/** The longest window the control plane puts in one file. */
const MAX_DAYS = 31;
/** The most fields it puts in one file. */
const MAX_FIELDS = 16;

function windowProblem(from: string, to: string): string | null {
  if (!from || !to) return "Pick a start and an end.";
  const length = Date.parse(to) - Date.parse(from);
  if (length <= 0) return "The end must be after the start.";
  if (length > MAX_DAYS * 24 * HOUR) return `One file covers at most ${MAX_DAYS} days.`;
  return null;
}

/** Saves the raw values of an app as CSV: which metrics, between which dates. */
export function AppDataDownload({
  token,
  organizationId,
  deviceId,
  appName,
  streams,
  range,
}: {
  token: string;
  organizationId: string;
  deviceId: string;
  appName: string;
  /** The app's streams. A file holds one, because a row is a message. */
  streams: AppStream[];
  /** The range on screen, which the dates start from. */
  range: TelemetryRange;
}) {
  const id = useId();
  const root = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const [open, setOpen] = useState(false);
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  // Dates nobody touched mean the range on screen, up to this second.
  const [edited, setEdited] = useState(false);
  const [streamName, setStreamName] = useState(
    // The one with the most metrics, rather than the app's alerts.
    () => streams.reduce((a, b) => (b.fields.length > a.fields.length ? b : a)).stream,
  );
  const [picked, setPicked] = useState<string[]>([]);
  const [downloading, setDownloading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const found = streams.find((s) => s.stream === streamName);
  const stream = found ?? streams[0];
  // The list refreshes under an open form: only what the stream still has counts, and
  // another stream is the person's choice.
  const fields = picked.filter((f) => stream.fields.includes(f));
  const problem =
    (found ? null : `${streamName} has no data in this range any more. Choose a stream.`) ??
    (edited ? windowProblem(from, to) : null) ??
    (fields.length === 0
      ? "Pick at least one metric."
      : fields.length > MAX_FIELDS
        ? `One file holds at most ${MAX_FIELDS} metrics.`
        : null);

  useEffect(() => {
    if (!open) return;
    const close = (event: MouseEvent) => {
      if (!root.current?.contains(event.target as Node)) setOpen(false);
    };
    document.addEventListener("mousedown", close);
    return () => document.removeEventListener("mousedown", close);
  }, [open]);

  function choose(next: AppStream) {
    setStreamName(next.stream);
    setPicked(next.fields.slice(0, MAX_FIELDS));
  }

  function toggle() {
    if (!open) {
      choose(stream);
      setEdited(false);
      // Start from the window on screen.
      const now = Date.now();
      setFrom(toLocalInput(new Date(now - RANGE_MS[range])));
      setTo(toLocalInput(new Date(now)));
      setError(null);
    }
    setOpen(!open);
  }

  async function download(window: { range: TelemetryRange } | { start: string; end: string }) {
    setDownloading(true);
    setError(null);
    try {
      const { blob, fileName } = await downloadDeviceAppTelemetryCsv(
        token,
        organizationId,
        deviceId,
        {
          applicationId: stream.application_id,
          stream: stream.stream,
          fields,
          ...window,
        },
      );
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = fileName;
      link.click();
      URL.revokeObjectURL(url);
      setOpen(false);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "The download failed. Try again.");
    } finally {
      setDownloading(false);
    }
  }

  function onSubmit(event: FormEvent) {
    event.preventDefault();
    if (downloading || problem) return;
    void download(
      edited ? { start: new Date(from).toISOString(), end: new Date(to).toISOString() } : { range },
    );
  }

  const Icon = downloading ? Loader2 : Download;
  return (
    <div
      ref={root}
      className="relative shrink-0"
      onKeyDown={(event) => {
        if (event.key === "Escape" && open) {
          setOpen(false);
          trigger.current?.focus();
        }
      }}
    >
      <Button
        ref={trigger}
        type="button"
        size="sm"
        variant="ghost"
        onClick={toggle}
        aria-label={`Download CSV of ${appName}`}
        aria-haspopup="dialog"
        aria-expanded={open}
      >
        <Icon className={cn("h-3.5 w-3.5", downloading && "animate-spin")} aria-hidden />
        <span className="hidden sm:inline">{downloading ? "Preparing…" : "Download CSV"}</span>
      </Button>
      {error && !open ? (
        <p
          role="alert"
          className="absolute right-0 z-20 mt-1 w-60 rounded-md border border-border bg-[var(--dialog)] p-2 text-xs text-destructive shadow-glow"
        >
          {error}
        </p>
      ) : null}

      {open ? (
        <form
          role="dialog"
          aria-label={`Download ${appName} as CSV`}
          onSubmit={onSubmit}
          className="absolute right-0 z-30 mt-2 w-80 max-w-[calc(100vw-5rem)] space-y-3 rounded-lg border border-border bg-[var(--dialog)] p-4 shadow-glow"
        >
          {(streams.length > 1 || !found) && (
            <div>
              <Label htmlFor={`${id}-stream`}>Stream</Label>
              <select
                id={`${id}-stream`}
                value={found?.stream ?? ""}
                onChange={(event) =>
                  choose(streams.find((s) => s.stream === event.target.value) ?? stream)
                }
                className="mt-1 block h-9 w-full rounded-md border border-input bg-field px-2 text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
              >
                {!found && (
                  <option value="" disabled>
                    Choose a stream
                  </option>
                )}
                {streams.map((s) => (
                  <option key={s.stream}>{s.stream}</option>
                ))}
              </select>
            </div>
          )}
          <fieldset hidden={!found}>
            <legend className="text-sm font-medium">Metrics</legend>
            <div className="mt-1 max-h-40 space-y-1 overflow-y-auto rounded-md border border-border p-2">
              {(stream.metrics ?? stream.fields.map((name) => ({ name, label: name }))).map(
                (metric) => (
                  <label key={metric.name} className="flex items-center gap-2 text-sm">
                    <input
                      type="checkbox"
                      checked={fields.includes(metric.name)}
                      onChange={() =>
                        setPicked((current) =>
                          current.includes(metric.name)
                            ? current.filter((f) => f !== metric.name)
                            : [...current, metric.name],
                        )
                      }
                    />
                    <span className="truncate" title={metric.name}>
                      {metric.label}{" "}
                      {metric.label !== metric.name && (
                        <span className="text-xs text-muted-foreground">{metric.name}</span>
                      )}
                    </span>
                  </label>
                ),
              )}
            </div>
          </fieldset>
          <div>
            <Label htmlFor={`${id}-from`}>From</Label>
            <Input
              id={`${id}-from`}
              type="datetime-local"
              className="mt-1 block h-9"
              autoFocus
              value={from}
              max={to || undefined}
              onChange={(event) => {
                setFrom(event.target.value);
                setEdited(true);
              }}
            />
          </div>
          <div>
            <Label htmlFor={`${id}-to`}>To</Label>
            <Input
              id={`${id}-to`}
              type="datetime-local"
              className="mt-1 block h-9"
              value={to}
              min={from || undefined}
              onChange={(event) => {
                setTo(event.target.value);
                setEdited(true);
              }}
            />
          </div>
          {problem || error ? (
            <p role="alert" className="text-xs text-destructive">
              {problem ?? error}
            </p>
          ) : (
            <p className="text-xs text-muted-foreground">
              Your local time, up to {MAX_DAYS} days. Times in the file are UTC.
            </p>
          )}
          <Button
            type="submit"
            size="sm"
            className="w-full"
            disabled={downloading || problem !== null}
          >
            <Icon className={cn("h-4 w-4", downloading && "animate-spin")} aria-hidden />
            {downloading ? "Preparing…" : "Download"}
          </Button>
        </form>
      ) : null}
    </div>
  );
}
