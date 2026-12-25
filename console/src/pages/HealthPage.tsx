import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";

import { getSystemUptime, type ServiceHealth, type ServiceUptime } from "@/api/systemHealth";
import { useAuth } from "@/auth/AuthContext";
import { usePlatformAdmin } from "@/auth/usePlatformAdmin";
import { AlertChannels } from "@/components/health/AlertChannels";
import { PastProblems } from "@/components/health/PastProblems";
import { ServiceStatusBadge } from "@/components/health/ServiceStatusBadge";
import { UptimeBar } from "@/components/health/UptimeBar";
import { byUrgency, isBroken, useSystemHealth } from "@/components/health/useSystemHealth";
import { Loading } from "@/components/ui/loading";
import { RefreshButton } from "@/components/ui/refresh-button";
import { useRefreshAction } from "@/components/ui/use-refresh-action";
import { fetchHealth } from "@/lib/api";

const DAYS = 30;

export function HealthPage() {
  const { token } = useAuth();
  const platformAdmin = usePlatformAdmin();
  if (token && platformAdmin) return <SystemHealth token={token} />;
  return (
    <section className="mx-auto max-w-4xl space-y-4">
      <h1 className="text-3xl font-semibold tracking-tight">System health</h1>
      <p className="text-foreground">
        Only platform admins, the people who run this installation, can see this page.
      </p>
      {token ? (
        <p className="text-muted-foreground">
          If you became one just now, log out and sign in again.
        </p>
      ) : (
        <Link to="/login" className="text-link hover:underline">
          Sign in
        </Link>
      )}
    </section>
  );
}

function SystemHealth({ token }: { token: string }) {
  // Needs no database: tells "the main server is down" from "the list could not be loaded".
  const server = useQuery({
    queryKey: ["health"],
    queryFn: fetchHealth,
    refetchInterval: 30_000,
    retry: false,
  });
  const health = useSystemHealth(token);
  // Comes from the database, so the page must do without it while that is down.
  const uptime = useQuery({
    queryKey: ["system-uptime", token],
    queryFn: () => getSystemUptime(token, DAYS),
    refetchInterval: 60_000,
    retry: false,
  });
  const { refreshing, refresh } = useRefreshAction(() =>
    Promise.all([server.refetch(), health.refetch(), uptime.refetch()]),
  );
  const services = byUrgency(health.data?.services ?? []);

  return (
    <section className="mx-auto max-w-4xl space-y-6">
      <div className="flex items-start justify-between gap-4">
        <div>
          <h1 className="text-3xl font-semibold tracking-tight">System health</h1>
          <p className="mt-2 max-w-2xl text-muted-foreground">
            MeteorCloud is made of several services that work together. Here you see what each one
            is for, whether it works, and what is affected when it does not.
          </p>
        </div>
        <RefreshButton label="Check again" spinning={refreshing} onClick={refresh} />
      </div>

      {server.isError ? (
        <div role="alert" className="rounded-lg border border-ember bg-card p-6">
          <p className="text-lg font-semibold text-foreground">The main server does not answer</p>
          <p className="mt-1 text-muted-foreground">
            Nothing in MeteorCloud can be used until it is back. Apps on your devices keep running.
            Check your internet connection first, then ask the person who runs your server.
          </p>
        </div>
      ) : health.isLoading ? (
        <Loading label="Checking services…" />
      ) : health.isError ? (
        <div role="alert" className="rounded-lg border border-ember bg-card p-6">
          <p className="font-semibold text-foreground">The services could not be checked</p>
          <p className="mt-1 text-muted-foreground">{health.error.message}</p>
        </div>
      ) : (
        health.data && (
          <>
            <Summary services={services} checkedAt={health.data.checked_at} />
            <ul className="divide-y divide-border rounded-lg border border-border bg-card shadow-glow">
              {services.map((service) => (
                <ServiceRow
                  key={service.key}
                  service={service}
                  uptime={uptime.data?.services.find((item) => item.key === service.key)}
                />
              ))}
            </ul>
            {uptime.data && <PastProblems incidents={uptime.data.incidents} days={DAYS} />}
            {uptime.data?.monitoring && <AlertChannels token={token} />}
          </>
        )
      )}
    </section>
  );
}

function Summary({ services, checkedAt }: { services: ServiceHealth[]; checkedAt: string }) {
  const broken = services.filter(isBroken).length;
  return (
    <div>
      <p className="text-lg font-semibold text-foreground">
        {broken === 0
          ? "Everything that is switched on is working"
          : `${broken} ${broken === 1 ? "service needs" : "services need"} attention`}
      </p>
      <p className="text-sm text-muted-foreground">
        Last checked {new Date(checkedAt).toLocaleTimeString()}
      </p>
    </div>
  );
}

function ServiceRow({ service, uptime }: { service: ServiceHealth; uptime?: ServiceUptime }) {
  return (
    <li className="flex items-start justify-between gap-4 p-5">
      <div className="min-w-0">
        <h2 className="font-semibold text-foreground">
          {service.name}{" "}
          <span className="text-sm font-normal text-muted-foreground">
            {service.technical_name}
          </span>
        </h2>
        <p className="mt-1 text-sm text-muted-foreground">{service.description}</p>
        {service.status !== "working" && (
          <p className="mt-2 text-sm text-foreground">
            <span className="font-semibold">
              {service.status === "off" ? "While it is off: " : "What does not work now: "}
            </span>
            {service.impact}
          </p>
        )}
        {uptime && service.status !== "off" && <UptimeBar uptime={uptime} />}
      </div>
      <ServiceStatusBadge status={service.status} />
    </li>
  );
}
