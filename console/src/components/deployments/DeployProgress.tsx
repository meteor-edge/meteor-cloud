import type { DeploymentCounts } from "@/api/fleet";

/** A bar of succeeded / failed / in-flight devices with the numbers next to it. */
export function DeployProgress({ counts }: { counts: DeploymentCounts }) {
  const target = counts.total - counts.skipped;
  const failed = counts.failed + counts.timed_out;
  const inFlight = counts.pending + counts.updating;
  const pct = (value: number) => (target > 0 ? `${(value / target) * 100}%` : "0%");
  const parts = [`${counts.succeeded}/${target} succeeded`];
  if (inFlight > 0) parts.push(`${inFlight} installing`);
  if (counts.queued > 0) parts.push(`${counts.queued} queued`);
  if (failed > 0) parts.push(`${failed} failed`);
  if (counts.cancelled > 0) parts.push(`${counts.cancelled} cancelled`);
  if (counts.skipped > 0) parts.push(`${counts.skipped} skipped`);
  return (
    <div className="min-w-[160px] space-y-1">
      <div
        className="flex h-1.5 w-full overflow-hidden rounded-full bg-muted"
        role="progressbar"
        aria-label="Devices finished"
        aria-valuemin={0}
        aria-valuemax={target}
        aria-valuenow={counts.succeeded + failed}
      >
        <span className="bg-emerald-500" style={{ width: pct(counts.succeeded) }} />
        <span className="bg-destructive" style={{ width: pct(failed) }} />
        <span className="animate-pulse bg-sky-500" style={{ width: pct(inFlight) }} />
      </div>
      <p className="text-xs text-muted-foreground">{parts.join(" · ")}</p>
    </div>
  );
}
