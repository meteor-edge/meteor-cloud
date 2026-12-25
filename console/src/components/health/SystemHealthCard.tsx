import { Link } from "react-router-dom";

import { isPlatformAdmin } from "@/auth/usePlatformAdmin";
import { ServiceStatusBadge } from "@/components/health/ServiceStatusBadge";
import { byUrgency, isBroken, useSystemHealth } from "@/components/health/useSystemHealth";
import { Loading } from "@/components/ui/loading";

const MAX_SHOWN = 4;

/** Short summary for the overview: is MeteorCloud itself OK, and if not, what does not work. */
export function SystemHealthCard({ token }: { token: string | null }) {
  return token && isPlatformAdmin(token) ? <Card token={token} /> : null;
}

function Card({ token }: { token: string }) {
  const health = useSystemHealth(token);
  const services = byUrgency(health.data?.services ?? []);
  const broken = services.filter(isBroken);
  const off = services.filter((service) => service.status === "off");
  const working = services.length - broken.length - off.length;

  return (
    <section
      aria-label="System health"
      className="rounded-lg border border-border bg-card p-6 shadow-glow"
    >
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <p className="text-xs font-semibold uppercase tracking-[0.14em] text-link">System</p>
          <h2 className="mt-1 text-lg font-semibold text-foreground">System health</h2>
        </div>
        <Link to="/system-health" className="text-sm font-medium text-link hover:underline">
          See all services
        </Link>
      </div>
      {health.isLoading && <Loading size="sm" label="Checking services…" className="mt-3" />}
      {health.isError && (
        <p className="mt-3 text-muted-foreground">The services could not be checked right now.</p>
      )}
      {health.data && !health.isError && (
        <>
          <p className="mt-3 text-foreground">
            {broken.length === 0
              ? "Everything that is switched on is working."
              : `${broken.length} of ${services.length} services ${broken.length === 1 ? "needs" : "need"} attention.`}{" "}
            <span className="text-muted-foreground">
              {working} working{off.length > 0 && ` · ${off.length} switched off`}
            </span>
          </p>
          {broken.length > 0 && (
            <ul className="mt-4 space-y-3">
              {broken.slice(0, MAX_SHOWN).map((service) => (
                <li key={service.key} className="flex items-start justify-between gap-4">
                  <div className="min-w-0">
                    <p className="font-medium text-foreground">{service.name}</p>
                    <p className="text-sm text-muted-foreground">{service.impact}</p>
                  </div>
                  <ServiceStatusBadge status={service.status} />
                </li>
              ))}
            </ul>
          )}
          {broken.length > MAX_SHOWN && (
            <p className="mt-3 text-sm text-muted-foreground">
              And {broken.length - MAX_SHOWN} more.
            </p>
          )}
        </>
      )}
    </section>
  );
}
