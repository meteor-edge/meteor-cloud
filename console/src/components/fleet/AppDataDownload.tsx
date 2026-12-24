import { useEffect, useId, useRef, useState, type FormEvent } from "react";
import { CalendarRange, Download, Loader2 } from "lucide-react";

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

function windowProblem(from: string, to: string): string | null {
  if (!from || !to) return "Pick a start and an end.";
  const length = Date.parse(to) - Date.parse(from);
  if (length <= 0) return "The end must be after the start.";
  if (length > MAX_DAYS * 24 * HOUR) return `One file covers at most ${MAX_DAYS} days.`;
  return null;
}

/** Saves an app stream as CSV: the charted range in one click, or chosen dates. */
export function AppDataDownload({
  token,
  organizationId,
  deviceId,
  stream,
  fields,
  range,
}: {
  token: string;
  organizationId: string;
  deviceId: string;
  stream: AppStream;
  /** Fields ticked for the download. */
  fields: string[];
  range: TelemetryRange;
}) {
  const id = useId();
  const root = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const [open, setOpen] = useState(false);
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [downloading, setDownloading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const problem = windowProblem(from, to);
  const blocked = downloading || fields.length === 0;

  useEffect(() => {
    if (!open) return;
    const close = (event: MouseEvent) => {
      if (!root.current?.contains(event.target as Node)) setOpen(false);
    };
    document.addEventListener("mousedown", close);
    return () => document.removeEventListener("mousedown", close);
  }, [open]);

  function toggle() {
    if (!open) {
      // Start from the window on screen.
      const now = Date.now();
      setFrom(toLocalInput(new Date(now - RANGE_MS[range])));
      setTo(toLocalInput(new Date(now)));
      setError(null);
    }
    setOpen(!open);
  }

  async function download(window?: { start: string; end: string }) {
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
          ...(window ?? { range }),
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
    if (blocked || problem) return;
    void download({ start: new Date(from).toISOString(), end: new Date(to).toISOString() });
  }

  const Icon = downloading ? Loader2 : Download;
  const segment =
    "inline-flex h-8 items-center gap-1.5 text-xs font-medium text-foreground transition-colors hover:bg-[var(--tab-hover)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:pointer-events-none disabled:opacity-50";

  return (
    <div
      ref={root}
      className="relative"
      onKeyDown={(event) => {
        if (event.key === "Escape" && open) {
          setOpen(false);
          trigger.current?.focus();
        }
      }}
    >
      <div className="inline-flex rounded-md border border-border bg-field">
        <button
          type="button"
          onClick={() => void download()}
          disabled={blocked}
          className={cn(segment, "rounded-l-md px-2.5")}
          title={`Raw values of the selected fields in the last ${range}, one row per message`}
        >
          <Icon
            className={cn("h-3.5 w-3.5 text-meteor-cyan", downloading && "animate-spin")}
            aria-hidden
          />
          {downloading
            ? "Preparing…"
            : `Download CSV (${fields.length} field${fields.length === 1 ? "" : "s"})`}
        </button>
        <button
          ref={trigger}
          type="button"
          onClick={toggle}
          disabled={blocked}
          className={cn(
            segment,
            "rounded-r-md border-l border-border px-2",
            open && "bg-[var(--tab-hover)]",
          )}
          aria-label="Choose dates to download"
          aria-haspopup="dialog"
          aria-expanded={open}
          title="Choose dates to download"
        >
          <CalendarRange className="h-3.5 w-3.5" aria-hidden />
        </button>
      </div>

      {error && !open ? (
        <p role="alert" className="mt-1 max-w-xs text-xs text-destructive">
          {error}
        </p>
      ) : null}

      {open ? (
        <form
          role="dialog"
          aria-label="Download dates"
          onSubmit={onSubmit}
          className="absolute left-0 z-30 mt-2 w-72 max-w-[calc(100vw-5rem)] space-y-3 rounded-lg border border-border bg-[var(--dialog)] p-4 shadow-glow sm:left-auto sm:right-0"
        >
          <div>
            <Label htmlFor={`${id}-from`}>From</Label>
            <Input
              id={`${id}-from`}
              type="datetime-local"
              className="mt-1 block h-9"
              autoFocus
              value={from}
              max={to || undefined}
              onChange={(event) => setFrom(event.target.value)}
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
              onChange={(event) => setTo(event.target.value)}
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
          <Button type="submit" size="sm" className="w-full" disabled={blocked || problem !== null}>
            <Icon className={cn("h-4 w-4", downloading && "animate-spin")} aria-hidden />
            {downloading ? "Preparing…" : "Download these dates"}
          </Button>
        </form>
      ) : null}
    </div>
  );
}
