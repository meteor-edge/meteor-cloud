import type { DeviceSoftwareDetail, SnapshotContainer, SoftwareActionKind } from "@/api/fleet";
import { Button } from "@/components/ui/button";
import { cn, formatBytes, formatDateTime, formatDuration } from "@/lib/utils";

export type ServiceOrder = (kind: SoftwareActionKind, service: string) => void;

function time(value: string): string {
  // Docker writes 0001-01-01 for "never".
  const at = Date.parse(value);
  return Number.isNaN(at) || at <= 0 ? "—" : formatDateTime(value);
}

function Panel({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <section className="space-y-3 rounded-lg border border-border bg-card p-4 shadow-glow sm:p-6">
      <h2 className="text-lg font-semibold">{title}</h2>
      {children}
    </section>
  );
}

/** A label and its value. Long text stays on one line, cut with …; hover shows it whole. */
function Fact({
  label,
  value,
  wide = false,
}: {
  label: string;
  value: React.ReactNode;
  wide?: boolean;
}) {
  const text = typeof value === "string" ? value : undefined;
  return (
    <div className={cn("min-w-0", wide && "sm:col-span-2")}>
      <dt className="text-xs text-muted-foreground">{label}</dt>
      <dd className={cn("text-sm", text !== undefined && "truncate")} title={text || undefined}>
        {value || "—"}
      </dd>
    </div>
  );
}

/** ``repo/app:1.2@sha256:…`` → ``repo/app:1.2``: the digest is shown on hover. */
function shortImage(image: string): string {
  const at = image.indexOf("@sha256:");
  return at > 0 ? image.slice(0, at) : image;
}

/** Text cut to one line with …, whole on hover. */
function Cut({ text, className }: { text: string; className?: string }) {
  return (
    <span className={cn("block truncate", className)} title={text}>
      {text}
    </span>
  );
}

/** A part most people do not need: closed until opened. */
function More({ summary, children }: { summary: string; children: React.ReactNode }) {
  return (
    <details className="group rounded-md border border-border">
      <summary className="cursor-pointer select-none px-3 py-2 text-sm text-muted-foreground hover:text-foreground">
        {summary}
      </summary>
      <div className="border-t border-border p-3">{children}</div>
    </details>
  );
}

function ports(container: SnapshotContainer): string {
  return container.ports
    .map((p) =>
      p.host_port
        ? `${p.host_ip && p.host_ip !== "0.0.0.0" ? `${p.host_ip}:` : ""}${p.host_port} → ${p.container}`
        : p.container,
    )
    .join(", ");
}

function ago(value: string, now: number): string | null {
  const at = Date.parse(value);
  if (Number.isNaN(at) || at <= 0) {
    return null;
  }
  const seconds = Math.max(0, Math.round((now - at) / 1000));
  const days = Math.floor(seconds / 86_400);
  return days >= 2 ? `${days} days` : formatDuration(seconds);
}

/** Like the STATUS column of docker ps. Without ``live`` the device may have changed since. */
function status(c: SnapshotContainer, now: number, live: boolean): string {
  const health = c.health && c.health !== "none" ? ` (${c.health})` : "";
  if (c.running) {
    const up = live ? ago(c.started_at, now) : null;
    return `${c.state === "running" ? "Up" : c.state}${up ? ` ${up}` : ""}${health}`;
  }
  if (c.state === "exited" || c.state === "dead") {
    const since = ago(c.finished_at, now);
    return `Exited (${c.exit_code})${since ? ` ${since} ago` : ""}`;
  }
  return c.state;
}

/** The workload's containers like docker ps, plus what they use. */
function ContainerTable({
  containers,
  now,
  live,
}: {
  containers: SnapshotContainer[];
  now: number;
  live: boolean;
}) {
  const heads = ["Name", "Image", "Status", "Ports", "CPU", "Memory", "Disk"];
  return (
    <div className="overflow-x-auto">
      <table className="w-full min-w-[720px] table-fixed text-left text-sm">
        <colgroup>
          <col className="w-[20%]" />
          <col className="w-[22%]" />
          <col className="w-[16%]" />
          <col className="w-[14%]" />
          <col className="w-[7%]" />
          <col className="w-[11%]" />
          <col className="w-[10%]" />
        </colgroup>
        <thead className="text-xs text-muted-foreground">
          <tr>
            {heads.map((head) => (
              <th key={head} className="py-1.5 pr-3 font-medium">
                {head}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {containers.map((c) => {
            const created = c.created_at ? ago(c.created_at, now) : null;
            return (
              <tr key={c.id || c.name} className="border-t border-border tabular-nums">
                <td className="py-1.5 pr-3 font-medium">
                  <Cut text={c.name} />
                </td>
                <td className="py-1.5 pr-3 text-muted-foreground">
                  {c.image ? (
                    <span className="block truncate" title={c.image}>
                      {shortImage(c.image)}
                    </span>
                  ) : (
                    "—"
                  )}
                </td>
                <td
                  className={cn(
                    "py-1.5 pr-3",
                    c.running && c.health !== "unhealthy" ? "text-aurora" : "text-ember",
                  )}
                >
                  <span
                    className="block truncate"
                    title={created ? `Created ${created} ago` : undefined}
                  >
                    {status(c, now, live)}
                  </span>
                </td>
                <td className="py-1.5 pr-3">
                  <Cut text={ports(c) || "—"} />
                </td>
                <td className="py-1.5 pr-3">
                  {c.stats ? `${c.stats.cpu_percent.toFixed(1)}%` : "—"}
                </td>
                <td className="truncate py-1.5 pr-3">
                  {!c.stats
                    ? "—"
                    : c.stats.memory_bytes > 0
                      ? formatBytes(c.stats.memory_bytes)
                      : "Not measured"}
                </td>
                <td className="truncate py-1.5">
                  {c.size_rw != null ? formatBytes(c.size_rw) : "—"}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

type Stats = NonNullable<SnapshotContainer["stats"]>;

function Meter({ label, percent, text }: { label: string; percent: number; text: string }) {
  const width = Math.min(100, Math.max(0, percent));
  return (
    <div className="min-w-0">
      <div className="flex items-baseline justify-between gap-2 text-xs">
        <span className="text-muted-foreground">{label}</span>
        <span className="tabular-nums">{text}</span>
      </div>
      <div
        className="mt-1 h-1.5 overflow-hidden rounded bg-muted"
        role="meter"
        aria-label={label}
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={Math.round(width)}
      >
        <div
          className={cn("h-full", width >= 90 ? "bg-ember" : "bg-aurora")}
          style={{ width: `${width}%` }}
        />
      </div>
    </div>
  );
}

/** CPU (100% is one core), memory against its limit, network, disk and processes. */
function Usage({ container, stats }: { container: SnapshotContainer; stats: Stats }) {
  const cores = container.nano_cpus > 0 ? container.nano_cpus / 1e9 : 1;
  return (
    <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
      <Meter
        label="CPU"
        percent={stats.cpu_percent / cores}
        text={`${stats.cpu_percent.toFixed(1)}%${container.nano_cpus > 0 ? ` of ${cores} CPU` : ""}`}
      />
      {stats.memory_bytes > 0 ? (
        <Meter
          label="Memory"
          percent={stats.memory_percent}
          text={`${formatBytes(stats.memory_bytes)}${
            container.memory_limit > 0 ? ` of ${formatBytes(container.memory_limit)}` : ""
          }`}
        />
      ) : (
        // No running container uses 0 B: the kernel does not count (Raspberry Pi OS default).
        <Fact label="Memory" value="Not measured on this device" />
      )}
      <Fact
        label="Network in / out"
        value={`${formatBytes(stats.net_rx_bytes)} / ${formatBytes(stats.net_tx_bytes)}`}
      />
      <Fact
        label="Disk read / written"
        value={`${formatBytes(stats.block_read_bytes)} / ${formatBytes(stats.block_write_bytes)}`}
      />
    </div>
  );
}

/** What the workload uses in total, and what Docker keeps on the device. */
function Resources({ software }: { software: DeviceSoftwareDetail }) {
  const snapshot = software.snapshot!;
  const stats = snapshot.containers.flatMap((c) => (c.stats ? [c.stats] : []));
  const sum = (pick: (s: Stats) => number) => stats.reduce((n, s) => n + pick(s), 0);
  const sized = snapshot.volumes.filter((v) => v.size != null);
  const disk = snapshot.disk;
  if (stats.length === 0 && sized.length === 0 && !disk) {
    return null;
  }
  const reclaimable = disk?.items.reduce((n, i) => n + i.reclaimable, 0) ?? 0;
  return (
    <Panel title="Resources">
      <dl className="grid gap-3 sm:grid-cols-3 lg:grid-cols-6">
        <Fact
          label="Containers running"
          value={`${snapshot.containers.filter((c) => c.running).length} of ${snapshot.containers.length}`}
        />
        {stats.length > 0 && (
          <>
            <Fact label="CPU (100% = 1 core)" value={`${sum((s) => s.cpu_percent).toFixed(1)}%`} />
            {stats.every((s) => s.memory_bytes > 0) && (
              <Fact label="Memory" value={formatBytes(sum((s) => s.memory_bytes))} />
            )}
            <Fact label="Processes" value={String(sum((s) => s.pids))} />
          </>
        )}
        {snapshot.images.length > 0 && (
          <Fact
            label="Images"
            value={formatBytes(snapshot.images.reduce((n, i) => n + i.size, 0))}
          />
        )}
        {sized.length > 0 && (
          <Fact label="Volumes" value={formatBytes(sized.reduce((n, v) => n + (v.size ?? 0), 0))} />
        )}
      </dl>
      {disk && disk.items.length > 0 && (
        <More summary={`Docker storage on this device (${formatBytes(reclaimable)} reclaimable)`}>
          <p className="mb-2 text-sm text-muted-foreground">
            All software on this device: {formatBytes(reclaimable)} reclaimable, as Docker counts
            it. Measured {time(disk.taken_at)}.
          </p>
          <div className="overflow-x-auto">
            <table className="w-full text-left text-sm">
              <thead className="text-xs text-muted-foreground">
                <tr>
                  <th className="py-1.5 pr-3 font-medium">Type</th>
                  <th className="py-1.5 pr-3 font-medium">In use</th>
                  <th className="py-1.5 pr-3 font-medium">Size</th>
                  <th className="py-1.5 font-medium">Reclaimable</th>
                </tr>
              </thead>
              <tbody>
                {disk.items.map((i) => (
                  <tr key={i.type} className="border-t border-border tabular-nums">
                    <td className="py-1.5 pr-3">{i.type}</td>
                    <td className="py-1.5 pr-3">
                      {i.active} of {i.total}
                    </td>
                    <td className="py-1.5 pr-3">{formatBytes(i.size)}</td>
                    <td className="py-1.5">{formatBytes(i.reclaimable)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </More>
      )}
    </Panel>
  );
}

function ContainerCard({
  container,
  compose,
  stopped,
  onService,
}: {
  container: SnapshotContainer;
  compose: boolean;
  stopped: boolean;
  onService?: ServiceOrder;
}) {
  const bad = container.health === "unhealthy" || container.oom_killed;
  return (
    <li className="space-y-3 rounded-md border border-border p-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="min-w-0">
          <Cut text={container.service || container.name} className="font-medium" />
          {container.service && (
            <Cut text={container.name} className="text-xs text-muted-foreground" />
          )}
        </div>
        <p
          className={cn(
            "text-sm",
            container.running && !bad ? "text-aurora" : "text-muted-foreground",
            bad && "text-ember",
          )}
        >
          {container.state}
          {container.health && container.health !== "none" ? ` · ${container.health}` : ""}
          {container.oom_killed ? " · out of memory" : ""}
          {stopped ? " · stopped by user" : ""}
        </p>
      </div>
      {container.stats && <Usage container={container} stats={container.stats} />}
      <dl className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        <div className="min-w-0">
          <dt className="text-xs text-muted-foreground">Image</dt>
          <dd className="truncate text-sm" title={container.image}>
            {shortImage(container.image) || "—"}
          </dd>
        </div>
        <Fact label="Started" value={time(container.started_at)} />
        <Fact label="Restarts" value={String(container.restarts)} />
        {container.size_rw != null && <Fact label="Disk" value={formatBytes(container.size_rw)} />}
        {!container.running && (
          <Fact
            label="Last exit"
            value={`code ${container.exit_code} · ${time(container.finished_at)}`}
          />
        )}
        {container.restart_policy && (
          <Fact label="Restart policy" value={container.restart_policy} />
        )}
        <Fact label="Ports" value={ports(container)} />
        <Fact label="Networks" value={container.networks.join(", ")} />
        {container.mounts.length > 0 && (
          <Fact
            label="Mounts"
            wide
            value={
              <ul>
                {container.mounts.map((m) => {
                  const mount = `${m.name || m.source || m.type} → ${m.destination}${m.rw ? "" : " (read-only)"}`;
                  return (
                    <li key={m.destination}>
                      <Cut text={mount} />
                    </li>
                  );
                })}
              </ul>
            }
          />
        )}
      </dl>
      {compose && onService && container.service && (
        <div className="flex flex-wrap gap-2">
          {container.running && !stopped ? (
            <>
              <Button
                type="button"
                size="sm"
                variant="outline"
                onClick={() => onService("workload_restart", container.service)}
              >
                Restart service
              </Button>
              <Button
                type="button"
                size="sm"
                variant="outline"
                onClick={() => onService("workload_stop", container.service)}
              >
                Stop service
              </Button>
            </>
          ) : (
            <Button
              type="button"
              size="sm"
              variant="outline"
              onClick={() => onService("workload_start", container.service)}
            >
              Start service
            </Button>
          )}
        </div>
      )}
    </li>
  );
}

/** What the workload is made of: containers or the systemd unit, volumes, networks, images. */
export function SoftwareOverview({
  software,
  live,
  onService,
}: {
  software: DeviceSoftwareDetail;
  /** The device is online, so what ran then still counts up. */
  live: boolean;
  /** Set when the user may manage services one by one. */
  onService?: ServiceOrder;
}) {
  const snapshot = software.snapshot;
  if (!snapshot) {
    return (
      <p className="rounded-lg border border-dashed border-border p-6 text-sm text-muted-foreground">
        The device has not reported details of this software yet. That needs a current meteorcli;
        update it on the device page.
      </p>
    );
  }
  const unit = snapshot.unit;
  // The page asks again every few seconds, so this moves on.
  const now = Date.now();
  const unitUp = live && unit?.active_state === "active" ? ago(unit.active_since, now) : null;
  return (
    <div className="space-y-6">
      {snapshot.note && <p className="text-sm text-muted-foreground">{snapshot.note}</p>}
      {snapshot.truncated && (
        <p className="text-sm text-muted-foreground">
          This software is too large to show completely; some parts are left out.
        </p>
      )}
      <Resources software={software} />
      {snapshot.kind !== "systemd" && (
        <Panel title={snapshot.kind === "docker_compose" ? "Services" : "Container"}>
          {snapshot.containers.length === 0 ? (
            <p className="text-sm text-muted-foreground">No containers exist right now.</p>
          ) : (
            <>
              {/* A summary row per service; one service is shown by its card alone. */}
              {snapshot.containers.length > 1 && (
                <ContainerTable containers={snapshot.containers} now={now} live={live} />
              )}
              <ul className="space-y-3">
                {snapshot.containers.map((c) => (
                  <ContainerCard
                    key={c.id || c.name}
                    container={c}
                    compose={snapshot.kind === "docker_compose"}
                    stopped={
                      Boolean(software.stopped_by_user) &&
                      (snapshot.stopped_services.length === 0 ||
                        snapshot.stopped_services.includes(c.service))
                    }
                    onService={onService}
                  />
                ))}
              </ul>
            </>
          )}
        </Panel>
      )}
      {unit && (
        <Panel title="Unit">
          <dl className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
            <Fact label="State" value={`${unit.active_state} (${unit.sub_state})`} />
            <Fact label="At boot" value={unit.enabled} />
            <Fact label="Active since" value={time(unit.active_since)} />
            {unitUp && <Fact label="Uptime" value={unitUp} />}
            <Fact label="Restarts" value={String(unit.restarts)} />
            <Fact label="Last result" value={`${unit.result} · exit ${unit.exit_status}`} />
            {unit.memory_bytes != null && (
              <Fact label="Memory" value={formatBytes(unit.memory_bytes)} />
            )}
            {unit.cpu_seconds != null && (
              <Fact label="CPU time" value={formatDuration(Math.round(unit.cpu_seconds))} />
            )}
          </dl>
        </Panel>
      )}
      {(snapshot.volumes.length > 0 ||
        snapshot.networks.length > 0 ||
        snapshot.images.length > 0) && (
        <Panel title="Storage and network">
          <div className="space-y-2">
            {snapshot.volumes.length > 0 && (
              <More summary={`Volumes (${snapshot.volumes.length})`}>
                <ul className="space-y-1 text-sm">
                  {snapshot.volumes.map((v) => (
                    <li key={v.name} className="flex min-w-0 items-baseline gap-2">
                      <Cut text={v.name} className="min-w-0" />
                      <span className="shrink-0 text-muted-foreground">
                        {v.driver}
                        {v.size != null ? ` · ${formatBytes(v.size)}` : ""}
                      </span>
                    </li>
                  ))}
                </ul>
              </More>
            )}
            {snapshot.networks.length > 0 && (
              <More summary={`Networks (${snapshot.networks.length})`}>
                <ul className="space-y-1 text-sm">
                  {snapshot.networks.map((n) => {
                    const facts = [
                      n.driver,
                      n.scope,
                      n.internal ? "internal" : "",
                      n.subnets.join(", "),
                      n.gateways.length > 0 ? `gateway ${n.gateways.join(", ")}` : "",
                    ]
                      .filter(Boolean)
                      .join(" · ");
                    return (
                      <li key={n.name} className="flex min-w-0 items-baseline gap-2">
                        <Cut text={n.name} className="min-w-0 shrink-0 max-w-[50%]" />
                        <Cut text={facts} className="min-w-0 text-muted-foreground" />
                      </li>
                    );
                  })}
                </ul>
              </More>
            )}
            {snapshot.images.length > 0 && (
              <More summary={`Images (${snapshot.images.length})`}>
                <ul className="space-y-1 text-sm">
                  {snapshot.images.map((i) => (
                    <li key={i.id} className="flex min-w-0 items-baseline gap-2">
                      <span
                        className="min-w-0 truncate"
                        title={[i.tags.join(", ") || i.id, ...i.digests].join("\n")}
                      >
                        {i.tags.join(", ") || i.id}
                      </span>
                      <span className="shrink-0 text-muted-foreground">
                        {formatBytes(i.size)} · built {time(i.created)}
                      </span>
                    </li>
                  ))}
                </ul>
              </More>
            )}
          </div>
        </Panel>
      )}
    </div>
  );
}
