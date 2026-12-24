import { UnsupportedNote } from "@/components/fleet/UnsupportedNote";
import { RefreshButton } from "@/components/ui/refresh-button";
import { UPDATE_AGENT_HINT } from "@/lib/deviceSupport";
import { cn, formatBytes } from "@/lib/utils";

type Severity = "ok" | "warn" | "critical";

function metricNumber(metrics: Record<string, unknown> | null, key: string): number | null {
  if (!metrics || metrics[key] == null) {
    return null;
  }
  const value = metrics[key];
  const n = typeof value === "number" ? value : Number(value);
  return Number.isFinite(n) ? n : null;
}

function percentSeverity(percent: number): Severity {
  if (percent >= 90) {
    return "critical";
  }
  if (percent >= 75) {
    return "warn";
  }
  return "ok";
}

function temperatureSeverity(celsius: number): Severity {
  if (celsius >= 80) {
    return "critical";
  }
  if (celsius >= 65) {
    return "warn";
  }
  return "ok";
}

const severityStyles: Record<
  Severity,
  { bar: string; glow: string; value: string; chip: string; label: string }
> = {
  ok: {
    bar: "bg-gradient-to-r from-aurora to-meteor-cyan",
    glow: "shadow-[0_0_18px_color-mix(in_srgb,var(--aurora)_35%,transparent)]",
    value: "text-aurora",
    chip: "bg-aurora/15 text-aurora ring-aurora/30",
    label: "Healthy",
  },
  warn: {
    bar: "bg-gradient-to-r from-ember to-[#ffd27a]",
    glow: "shadow-[0_0_18px_color-mix(in_srgb,var(--ember)_40%,transparent)]",
    value: "text-ember",
    chip: "bg-ember/15 text-ember ring-ember/35",
    label: "Elevated",
  },
  critical: {
    bar: "bg-gradient-to-r from-flare to-ember",
    glow: "shadow-[0_0_20px_color-mix(in_srgb,var(--flare)_45%,transparent)]",
    value: "text-flare",
    chip: "bg-flare/15 text-flare ring-flare/40",
    label: "Critical",
  },
};

function diskFreeText(metrics: Record<string, unknown> | null): string | null {
  const used = metricNumber(metrics, "disk_used_bytes");
  const total = metricNumber(metrics, "disk_total_bytes");
  if (used == null || total == null || total <= 0 || used < 0 || used > total) {
    return null;
  }
  return `${formatBytes(total - used)} free of ${formatBytes(total)}`;
}

function Meter({
  label,
  value,
  display,
  fillPercent,
  severity,
  detail,
}: {
  label: string;
  value: number;
  display: string;
  fillPercent: number;
  severity: Severity;
  detail?: string | null;
}) {
  const width = Math.max(0, Math.min(100, fillPercent));
  const tone = severityStyles[severity];

  return (
    <div
      className={cn(
        "relative overflow-hidden rounded-xl border border-border bg-field/80 p-4",
        severity === "critical" && "border-flare/40",
        severity === "warn" && "border-ember/35",
      )}
    >
      <div
        aria-hidden
        className={cn(
          "pointer-events-none absolute inset-x-0 top-0 h-20 opacity-70",
          severity === "ok" &&
            "bg-[radial-gradient(ellipse_at_top,color-mix(in_srgb,var(--meteor-cyan)_18%,transparent),transparent_70%)]",
          severity === "warn" &&
            "bg-[radial-gradient(ellipse_at_top,color-mix(in_srgb,var(--ember)_20%,transparent),transparent_70%)]",
          severity === "critical" &&
            "bg-[radial-gradient(ellipse_at_top,color-mix(in_srgb,var(--flare)_22%,transparent),transparent_70%)]",
        )}
      />

      <div className="relative flex items-start justify-between gap-3">
        <div>
          <p className="text-[11px] font-semibold uppercase tracking-[0.14em] text-muted-foreground">
            {label}
          </p>
          <p className={cn("mt-1 text-2xl font-semibold tabular-nums tracking-tight", tone.value)}>
            {display}
          </p>
          {detail ? (
            <p className="mt-1 text-xs tabular-nums text-muted-foreground">{detail}</p>
          ) : null}
        </div>
        <span
          className={cn(
            "rounded-full px-2 py-0.5 text-[10px] font-semibold uppercase tracking-wide ring-1 ring-inset",
            tone.chip,
          )}
        >
          {tone.label}
        </span>
      </div>

      <div
        className="relative mt-4 h-2.5 overflow-hidden rounded-full bg-horizon/55"
        role="progressbar"
        aria-label={label}
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={Math.round(width)}
        aria-valuetext={`${display} (${tone.label})`}
      >
        <div
          className={cn(
            "h-full rounded-full transition-[width] duration-500 ease-out",
            tone.bar,
            width > 0 && tone.glow,
          )}
          style={{ width: `${width}%` }}
        />
      </div>

      <div className="relative mt-2 flex justify-between text-[10px] tabular-nums text-muted-foreground/80">
        <span>0</span>
        <span>50</span>
        <span>100</span>
      </div>

      <span className="sr-only">
        {label}: {value}
      </span>
    </div>
  );
}

/** A reading the device did not send: a muted tile that says why, never an empty spot. */
function MissingMeter({
  label,
  message,
  reason,
}: {
  label: string;
  message: string;
  reason?: string | null;
}) {
  return (
    <div className="rounded-xl border border-dashed border-border bg-field/40 p-4">
      <p className="text-[11px] font-semibold uppercase tracking-[0.14em] text-muted-foreground">
        {label}
      </p>
      <UnsupportedNote className="mt-2" reason={reason}>
        {message}
      </UnsupportedNote>
    </div>
  );
}

const READINGS = [
  { key: "cpu_percent", feature: "cpu", label: "CPU" },
  { key: "memory_percent", feature: "memory", label: "Memory" },
  { key: "disk_percent", feature: "disk", label: "Disk" },
  { key: "temperature_c", feature: "temperature", label: "Temperature" },
] as const;

/**
 * Live CPU / memory / disk / temperature gauges from mqtt_metrics. A reading the device
 * does not send gets a muted tile with the reason (capabilities.unsupported).
 */
export function DeviceResourceMeters({
  metrics,
  updatedAt,
  refreshing = false,
  onRefresh,
  unsupported = null,
}: {
  metrics: Record<string, unknown> | null;
  updatedAt?: string | null;
  refreshing?: boolean;
  onRefresh?: () => void;
  /** feature -> reason from the device; null when the agent does not report it. */
  unsupported?: Record<string, string> | null;
}) {
  const values = Object.fromEntries(READINGS.map((r) => [r.key, metricNumber(metrics, r.key)]));
  const reported = READINGS.some((r) => values[r.key] != null);
  // A device that never sent metrics (MQTT off, not connected yet) shows no card at all.
  if (!reported) {
    return null;
  }

  return (
    <div className="space-y-4 rounded-lg border border-border bg-card p-4 shadow-glow sm:p-5">
      <div className="flex flex-wrap items-end justify-between gap-2">
        <div>
          <p className="text-[11px] font-semibold uppercase tracking-[0.14em] text-meteor-cyan">
            Telemetry
          </p>
          <h2 className="mt-1 text-base font-semibold text-foreground">Live resources</h2>
        </div>
        <div className="flex items-center gap-2">
          {updatedAt ? <p className="text-xs text-muted-foreground">Updated {updatedAt}</p> : null}
          {onRefresh ? (
            <RefreshButton label="Refresh resources" spinning={refreshing} onClick={onRefresh} />
          ) : null}
        </div>
      </div>

      <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
        {READINGS.map((reading) => {
          const value = values[reading.key];
          if (value == null) {
            const reason = unsupported?.[reading.feature];
            return (
              <MissingMeter
                key={reading.key}
                label={reading.label}
                message={
                  reason
                    ? "Not available on this device."
                    : unsupported === null
                      ? `Not reported. ${UPDATE_AGENT_HINT}`
                      : "Waiting for the next report."
                }
                reason={reason}
              />
            );
          }
          const temperature = reading.key === "temperature_c";
          return (
            <Meter
              key={reading.key}
              label={reading.label}
              value={value}
              display={temperature ? `${value.toFixed(1)} °C` : `${value.toFixed(1)}%`}
              fillPercent={value}
              severity={temperature ? temperatureSeverity(value) : percentSeverity(value)}
              detail={reading.key === "disk_percent" ? diskFreeText(metrics) : null}
            />
          );
        })}
      </div>
    </div>
  );
}
