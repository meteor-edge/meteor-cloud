import type { ServiceUptime, UptimeDay } from "@/api/systemHealth";
import { cn } from "@/lib/utils";

/** Below this a day is marked as one with a problem: about 7 minutes. */
const GOOD_DAY = 99.5;

/** One bar per day, oldest first, with the uptime of the whole time next to it. */
export function UptimeBar({ uptime }: { uptime: ServiceUptime }) {
  if (uptime.percent === null) return null;
  return (
    <div className="mt-3 flex items-center gap-3">
      <div
        role="img"
        aria-label={`Worked ${uptime.percent}% of the last ${uptime.days.length} days`}
        className="flex h-5 min-w-0 max-w-xs flex-1 gap-0.5"
      >
        {uptime.days.map((day) => (
          <span
            key={day.day}
            title={describe(day)}
            className={cn(
              "min-w-0 flex-1 rounded-sm",
              day.percent === null
                ? "bg-border"
                : day.percent >= GOOD_DAY
                  ? "bg-aurora"
                  : "bg-ember",
            )}
          />
        ))}
      </div>
      <span className="whitespace-nowrap text-xs text-muted-foreground">
        {uptime.percent}% uptime
      </span>
    </div>
  );
}

function describe({ day, percent }: UptimeDay): string {
  const date = new Date(`${day}T00:00:00Z`).toLocaleDateString(undefined, {
    day: "numeric",
    month: "short",
    timeZone: "UTC",
  });
  return percent === null ? `${date}: not checked` : `${date}: worked ${percent}% of the time`;
}
