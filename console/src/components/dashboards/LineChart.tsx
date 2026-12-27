import { useMemo, useState, type KeyboardEvent, type PointerEvent } from "react";

import type { TelemetryPoint } from "@/api/fleet/telemetry";
import { formatReading, groupSpec, type ChartGroup } from "@/lib/dashboards";
import { formatAxisValue, splitSegments } from "@/lib/telemetry";
import { cn } from "@/lib/utils";
import { formatNumber } from "@/pages/rules/shared";

// Plot size in viewBox units; the SVG stretches to its box, and all text is HTML.
const W = 600;
const H = 160;

const HOUR = 3_600_000;

/** Labels that say enough for the window: hours in a day, days in a month, the year if it is not clear. */
function timeLabels(t0: number, t1: number) {
  const span = t1 - t0;
  const time: Intl.DateTimeFormatOptions = { hour: "2-digit", minute: "2-digit" };
  const day: Intl.DateTimeFormatOptions = { month: "short", day: "numeric" };
  if (new Date(t0).getFullYear() !== new Date().getFullYear()) day.year = "numeric";
  // A day of 25 hours, when the clocks change, is still one day.
  const tick = span <= 25 * HOUR ? time : span <= 72 * HOUR ? { ...day, ...time } : day;
  return {
    // A window of whole days ends at midnight: its last day is the one before.
    tick: (t: number) =>
      new Date(tick === day && t === t1 ? t - 1 : t).toLocaleString(undefined, tick),
    when: (t: number) => new Date(t).toLocaleString(undefined, { ...day, ...time }),
  };
}

/** Lines over time on one axis. A single line also shows its lowest-highest band. */
export function LineChart({
  group,
  start,
  end,
  bucketSeconds,
  period,
}: {
  group: ChartGroup;
  start: string;
  end: string;
  bucketSeconds: number;
  /** The time shown, in words: "the last 24h". */
  period: string;
}) {
  // A time, not a place in the list: new data must not move the crosshair.
  const [hover, setHover] = useState<number | null>(null);
  const { lines, unit } = group;
  const t0 = Date.parse(start);
  const t1 = Date.parse(end);
  const labels = timeLabels(t0, t1);
  const spec = useMemo(() => groupSpec(group), [group]);
  const [lo, hi] = spec.domain ?? [0, 1];
  // Every time any line has a point, for the crosshair.
  const times = useMemo(
    () =>
      [...new Set(lines.flatMap((l) => l.points.map((p) => Date.parse(p.t))))].sort(
        (a, b) => a - b,
      ),
    [lines],
  );
  const byTime = useMemo(
    () => lines.map((l) => new Map(l.points.map((p) => [Date.parse(p.t), p]))),
    [lines],
  );

  const time =
    hover == null || !times.length
      ? null
      : times.reduce((best, t) => (Math.abs(t - hover) < Math.abs(best - hover) ? t : best));

  const half = (bucketSeconds * 1000) / 2; // a point sits in the middle of its time step
  const x = (t: number) => Math.min(W, Math.max(0, ((t + half - t0) / Math.max(1, t1 - t0)) * W));
  const y = (v: number) => H - ((Math.min(hi, Math.max(lo, v)) - lo) / (hi - lo || 1)) * H;
  const at = (p: TelemetryPoint, v: number) =>
    `${x(Date.parse(p.t)).toFixed(1)},${y(v).toFixed(1)}`;

  function onMove(event: PointerEvent<HTMLDivElement>) {
    if (!times.length) return;
    const rect = event.currentTarget.getBoundingClientRect();
    const px = ((event.clientX - rect.left) / Math.max(1, rect.width)) * W;
    setHover(times.reduce((best, t) => (Math.abs(x(t) - px) < Math.abs(x(best) - px) ? t : best)));
  }

  function onKeyDown(event: KeyboardEvent<HTMLDivElement>) {
    const step = event.key === "ArrowLeft" ? -1 : event.key === "ArrowRight" ? 1 : 0;
    if (!step || !times.length) return;
    event.preventDefault();
    const from = time == null ? times.length - 1 : times.indexOf(time);
    setHover(times[Math.min(times.length - 1, Math.max(0, from + step))]);
  }

  const left = time != null ? (x(time) / W) * 100 : 0;
  const readings =
    time == null
      ? []
      : lines
          .map((line, i) => ({ line, point: byTime[i].get(time) }))
          .filter((r): r is { line: (typeof lines)[number]; point: TelemetryPoint } =>
            Boolean(r.point),
          );

  return (
    <div>
      {lines.length > 1 && (
        <ul className="mb-3 flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted-foreground">
          {lines.map((line) => (
            <li key={line.key} className="inline-flex min-w-0 max-w-[16rem] items-center gap-1.5">
              <span
                className="h-0.5 w-3 shrink-0 rounded-full"
                style={{ background: line.color }}
                aria-hidden
              />
              <span className="truncate" title={line.name}>
                {line.name}
              </span>
            </li>
          ))}
        </ul>
      )}
      <div className="flex gap-2">
        <div
          className="flex h-40 w-10 shrink-0 flex-col justify-between text-right text-[10px] tabular-nums text-muted-foreground"
          aria-hidden
        >
          {[hi, (lo + hi) / 2, lo].map((v, i) => (
            <span key={i} className="-my-1.5 leading-none">
              {unit === "B" || unit === "B/s" ? formatNumber(v, unit) : formatAxisValue(v, spec)}
            </span>
          ))}
        </div>
        <div
          className="relative h-40 min-w-0 flex-1 touch-pan-y rounded-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
          tabIndex={0}
          role="group"
          aria-label={`${group.label} over ${period}. Left and right arrows read values.`}
          onPointerMove={onMove}
          onPointerLeave={() => setHover(null)}
          onKeyDown={onKeyDown}
          onBlur={() => setHover(null)}
        >
          <svg
            viewBox={`0 0 ${W} ${H}`}
            preserveAspectRatio="none"
            className="absolute inset-0 h-full w-full overflow-visible"
            aria-hidden
          >
            {[0, 0.5, 1].map((f) => (
              <line
                key={f}
                x1={0}
                x2={W}
                y1={f * H}
                y2={f * H}
                stroke="var(--border)"
                strokeWidth={1}
                vectorEffect="non-scaling-stroke"
              />
            ))}
            {lines.map((line) =>
              splitSegments(line.points, bucketSeconds).map((segment, i) => (
                <g key={`${line.key}:${i}`}>
                  {lines.length === 1 && segment.length > 1 && (
                    <path
                      d={`M${segment.map((p) => at(p, p.max)).join("L")}L${[...segment]
                        .reverse()
                        .map((p) => at(p, p.min))
                        .join("L")}Z`}
                      fill={line.color}
                      fillOpacity={0.14}
                    />
                  )}
                  {/* A lone point is a zero-length line: its round cap draws a dot. */}
                  <path
                    d={`M${segment.map((p) => at(p, p.avg)).join("L")}${segment.length === 1 ? "h0" : ""}`}
                    fill="none"
                    stroke={line.color}
                    strokeWidth={segment.length === 1 ? 6 : 2}
                    strokeLinejoin="round"
                    strokeLinecap="round"
                    vectorEffect="non-scaling-stroke"
                  />
                </g>
              )),
            )}
          </svg>
          {time != null && (
            <>
              <div
                className="pointer-events-none absolute inset-y-0 w-px bg-muted-foreground/60"
                style={{ left: `${left}%` }}
              />
              {readings.map(({ line, point }) => (
                <div
                  key={line.key}
                  className="pointer-events-none absolute h-2.5 w-2.5 -translate-x-1/2 -translate-y-1/2 rounded-full border-2 border-[var(--dialog)]"
                  style={{
                    left: `${left}%`,
                    top: `${(y(point.avg) / H) * 100}%`,
                    background: line.color,
                  }}
                />
              ))}
              <div
                role="status"
                className={cn(
                  "pointer-events-none absolute top-0 z-20 w-max max-w-[15rem] rounded-md border border-border bg-[var(--dialog)] px-2.5 py-1.5 text-xs shadow-glow",
                  left > 55 ? "-translate-x-[calc(100%+8px)]" : "translate-x-2",
                )}
                style={{ left: `${left}%` }}
              >
                <p className="text-muted-foreground">{labels.when(time)}</p>
                {readings.map(({ line, point }) => (
                  <p key={line.key} className="flex items-center gap-1.5">
                    {lines.length > 1 && (
                      <span
                        className="h-0.5 w-2.5 shrink-0 rounded-full"
                        style={{ background: line.color }}
                        aria-hidden
                      />
                    )}
                    <span className="shrink-0 whitespace-nowrap font-semibold tabular-nums text-foreground">
                      {formatReading(point.avg, unit)}
                    </span>
                    <span className="min-w-0 truncate text-muted-foreground">
                      {lines.length > 1
                        ? line.name
                        : `${formatReading(point.min, unit)} to ${formatReading(point.max, unit)}`}
                    </span>
                  </p>
                ))}
              </div>
            </>
          )}
        </div>
      </div>
      <div
        className="ml-12 mt-1.5 flex justify-between text-[10px] tabular-nums text-muted-foreground"
        aria-hidden
      >
        {[t0, (t0 + t1) / 2, t1].map((t) => (
          <span key={t}>{labels.tick(t)}</span>
        ))}
      </div>
    </div>
  );
}
