import type { Incident } from "@/api/systemHealth";
import { formatDateTime, formatDuration } from "@/lib/utils";

const SHOWN = 5;

export function PastProblems({ incidents, days }: { incidents: Incident[]; days: number }) {
  return (
    <section className="rounded-lg border border-border bg-card p-5 shadow-glow">
      <h2 className="text-lg font-semibold text-foreground">Problems in the last {days} days</h2>
      {incidents.length === 0 ? (
        <p className="mt-2 text-sm text-muted-foreground">None since the checks started.</p>
      ) : (
        <>
          <List incidents={incidents.slice(0, SHOWN)} />
          {incidents.length > SHOWN && (
            <details className="mt-2">
              <summary className="cursor-pointer text-sm text-link">
                Older problems ({incidents.length - SHOWN})
              </summary>
              <List incidents={incidents.slice(SHOWN)} />
            </details>
          )}
        </>
      )}
    </section>
  );
}

function List({ incidents }: { incidents: Incident[] }) {
  return (
    <ul className="mt-3 divide-y divide-border text-sm">
      {incidents.map((incident) => (
        <li key={incident.id} className="flex flex-wrap justify-between gap-x-4 py-2">
          <span className="font-medium text-foreground">{incident.name}</span>
          <span className="text-muted-foreground">
            {formatDateTime(incident.started_at)}
            {incident.ended_at
              ? `, for ${formatDuration((Date.parse(incident.ended_at) - Date.parse(incident.started_at)) / 1000)}`
              : ", not solved yet"}
          </span>
        </li>
      ))}
    </ul>
  );
}
