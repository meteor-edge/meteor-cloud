import type { AppWeb } from "@/api/fleet";
import type { ApplicationEndpoint, WorkloadKind } from "@/api/fleet/types";

/** What is deployed: a workload kind and its settings. */
type Workload = { kind: WorkloadKind; spec: Record<string, unknown> | null };

/** Same per-device workload key the control plane derives from a workload spec. */
export function workloadKey(workload: Workload): string {
  const spec = workload.spec ?? {};
  if (workload.kind === "systemd") return String(spec.unit_name ?? "");
  if (workload.kind === "docker") return String(spec.container_name ?? "");
  return String(spec.project_name ?? "");
}

export type HostPort = {
  port: number;
  loopbackOnly: boolean;
  protocol: string;
  /** The port inside the container that the device port forwards to. */
  containerPort?: string;
};

/** Host ports from Docker's `ports` short syntax (`8080:80`, `127.0.0.1:8080:80`, `53:53/udp`). */
export function dockerHostPorts(spec: Record<string, unknown> | null | undefined): HostPort[] {
  const raw = Array.isArray(spec?.ports) ? (spec.ports as unknown[]) : [];
  const result: HostPort[] = [];
  for (const item of raw) {
    const [mapping, protocol = "tcp"] = String(item).trim().split("/", 2);
    let hostIp: string | null = null;
    let parts: string[];
    if (mapping.startsWith("[")) {
      const close = mapping.indexOf("]");
      if (close === -1) continue;
      hostIp = mapping.slice(1, close);
      parts = mapping
        .slice(close + 1)
        .replace(/^:/, "")
        .split(":");
    } else {
      parts = mapping.split(":");
      if (parts.length === 3) hostIp = parts.shift() || null;
    }
    if (parts.length !== 2) continue;
    const port = Number(parts[0]);
    if (!Number.isInteger(port) || port < 1 || port > 65535) continue;
    result.push({
      port,
      protocol: protocol.toLowerCase(),
      loopbackOnly: hostIp === "127.0.0.1" || hostIp === "::1" || hostIp === "localhost",
      containerPort: parts[1],
    });
  }
  return result;
}

/** A device port the app maps, which a public address can reach. */
export type PublishablePort = HostPort & { service?: string };

/**
 * Device ports a public address can point at: a container's TCP host ports, or those of a stack's
 * services (a stack from the stack builder; an uploaded Compose file is not read). Null when the
 * console cannot tell (an uploaded Compose file): then any port may be typed.
 */
export function publishablePorts(workload: Workload | undefined): PublishablePort[] | null {
  if (!workload) return null;
  if (workload.kind === "docker") {
    return dockerHostPorts(workload.spec).filter((p) => p.protocol === "tcp");
  }
  const services = Array.isArray(workload.spec?.services)
    ? (workload.spec.services as { name?: unknown; ports?: unknown }[])
    : [];
  if (workload.kind === "docker_compose" && services.length > 0) {
    return services.flatMap((service) =>
      dockerHostPorts({ ports: service.ports })
        .filter((p) => p.protocol === "tcp")
        .map((p) => ({ ...p, service: String(service.name ?? "") })),
    );
  }
  return null;
}

/**
 * Port to prefill for "Publish on the internet": the one of the app's web page, else the first
 * reachable TCP port the app maps on the device.
 */
export function suggestedEndpointPort(
  workload: Workload | undefined,
  web: AppWeb | null = null,
): string {
  const ports = (publishablePorts(workload) ?? []).filter((p) => !p.loopbackOnly);
  // Without a port that leads to the web page, any other would publish something else.
  const match = !web
    ? ports[0]
    : ports.find(
        (p) =>
          p.containerPort === String(web.port) &&
          (!web.service || !p.service || p.service === web.service),
      );
  return match ? String(match.port) : "";
}

export type PortCheck = { level: "error" | "info"; message: string } | null;

/**
 * Checks the Publish port before submitting. The control plane enforces the same rules
 * (plus docker port clashes between workloads); this just says it earlier.
 */
export function checkEndpointPort(
  workload: Workload | undefined,
  port: number,
  endpoints: ApplicationEndpoint[],
): PortCheck {
  if (!workload || !Number.isInteger(port) || port < 1 || port > 65535) return null;
  const key = workloadKey(workload);
  const tcp = publishablePorts(workload);
  if (tcp !== null) {
    const owner = workload.kind === "docker" ? "This container" : "This stack";
    const match = tcp.find((p) => p.port === port);
    if (tcp.length === 0) {
      return {
        level: "error",
        message: `${owner} maps no port on the device, so nothing there listens on ${port}. Map one below (device port → container port).`,
      };
    }
    if (!match) {
      const inside = tcp.find((p) => p.containerPort === String(port));
      return {
        level: "error",
        message: inside
          ? `${port} is the port inside the container; on the device it is ${inside.port}. Publish ${inside.port}.`
          : `${owner} maps device port ${tcp.map((p) => p.port).join(", ")}; publish one of those, or map ${port} first.`,
      };
    }
    if (match?.loopbackOnly) {
      return {
        level: "error",
        message: `Port ${port} is bound to localhost only, so the public address cannot reach it.`,
      };
    }
  }
  const clash = endpoints.find(
    (e) => e.enabled && e.port === port && (!key || e.workload_key !== key),
  );
  if (clash) {
    return {
      level: "error",
      message: `Port ${port} is already published on this device for ${clash.workload_key ?? "another app"} (${clash.hostname}).`,
    };
  }
  return null;
}

/** The app's current public address on this device, which a redeploy keeps. */
export function existingEndpointFor(
  workload: Workload | undefined,
  endpoints: ApplicationEndpoint[],
): ApplicationEndpoint | undefined {
  if (!workload) return undefined;
  const key = workloadKey(workload);
  return key ? endpointOfWorkload(key, endpoints) : undefined;
}

/** As existingEndpointFor, for a workload key that is already known. */
export function endpointOfWorkload(
  key: string,
  endpoints: ApplicationEndpoint[],
): ApplicationEndpoint | undefined {
  // Same order as the API: enabled rows first, then by hostname.
  return endpoints
    .filter((e) => e.workload_key === key)
    .sort(
      (a, b) => Number(b.enabled) - Number(a.enabled) || a.hostname.localeCompare(b.hostname),
    )[0];
}
