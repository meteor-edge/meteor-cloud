import type { LogSource, WorkloadKind } from "@/api/fleet/types";

const WORKLOAD_KINDS = new Set<string>(["systemd", "docker", "docker_compose"]);

export function isWorkloadKind(value: string | null): value is WorkloadKind {
  return value !== null && WORKLOAD_KINDS.has(value);
}

/** The agent's own units, which run an OS update: the agent, its root helper, and the engine and guard units. */
function isOsUpdateSource(source: LogSource): boolean {
  if (source.kind === "journal") {
    return true;
  }
  return (
    source.kind === "systemd" &&
    (source.name === "meteorcli.service" ||
      source.name === "meteorcli-helper.service" ||
      source.name.startsWith("meteorcli-os-"))
  );
}

/** Log sources for one installed workload: its unit, its container, or its compose project.
 * An OS update has none of those: its output is in the agent's units and the journal. */
export function matchesWorkloadLogs(kind: WorkloadKind, workloadKey: string) {
  if (kind === "os_update") {
    return isOsUpdateSource;
  }
  return (source: LogSource) =>
    kind === "systemd"
      ? source.kind === "systemd" && source.name === workloadKey
      : source.kind === "docker" &&
        (kind === "docker_compose"
          ? source.project === workloadKey
          : source.name === workloadKey);
}

/** Device Access tab, logs open, scrolled to the logs panel, optionally one workload. */
export function deviceLogsHref(
  organizationId: string,
  deviceId: string,
  workload?: { kind: WorkloadKind; workloadKey: string },
): string {
  const params = new URLSearchParams({ tab: "logs" });
  if (workload) {
    params.set("kind", workload.kind);
    params.set("workload", workload.workloadKey);
  }
  return `/organizations/${organizationId}/devices/${deviceId}?${params.toString()}#device-logs`;
}

export function sourceKey(source: Pick<LogSource, "kind" | "name">): string {
  return source.kind === "journal" ? "journal" : `${source.kind}:${source.name}`;
}

export function sourceLabel(source: LogSource): string {
  if (source.kind === "journal") {
    return "System journal";
  }
  if (source.kind === "file") {
    return source.name.replace(/^\/var\/log\//, "");
  }
  return source.name;
}

type Group = { title: string; sources: LogSource[] };

/** Deployed workloads first, then containers, services, files, and the whole journal. */
export function groupSources(sources: LogSource[], deployed: string[]): Group[] {
  const deployedKeys = new Set(deployed);
  const isDeployed = (source: LogSource) =>
    deployedKeys.has(sourceKey(source)) ||
    (source.kind === "docker" && !!source.project && deployedKeys.has(`compose:${source.project}`));
  const groups: Group[] = [
    { title: "Deployed by MeteorCloud", sources: sources.filter(isDeployed) },
    { title: "Containers", sources: sources.filter((s) => s.kind === "docker" && !isDeployed(s)) },
    { title: "Services", sources: sources.filter((s) => s.kind === "systemd" && !isDeployed(s)) },
    { title: "Log files", sources: sources.filter((s) => s.kind === "file") },
    { title: "System", sources: sources.filter((s) => s.kind === "journal") },
  ];
  return groups.filter((group) => group.sources.length > 0);
}
