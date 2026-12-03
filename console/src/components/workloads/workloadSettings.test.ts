import { describe, expect, it } from "vitest";

import {
  workloadFields,
  workloadOptions,
  workloadProblems,
  workloadSettingsFrom,
} from "@/components/workloads/workloadSettings";

describe("workload settings", () => {
  it("gives each kind its options", () => {
    expect(workloadOptions("docker")).toEqual({
      ports: true,
      env: true,
      secrets: true,
      volumes: true,
      hostAccess: true,
      limits: true,
    });
    expect(workloadOptions("docker_compose")).toMatchObject({
      env: true,
      secrets: true,
      ports: false,
      hostAccess: false,
    });
    expect(Object.values(workloadOptions("systemd")).some(Boolean)).toBe(false);
  });

  it("reads a spec and gives the same fields back", () => {
    const spec = {
      ports: ["127.0.0.1:8080:80", "53/udp"],
      env: { MODE: "fast" },
      volumes: ["data:/data"],
      devices: ["/dev/video0"],
      binds: [],
      privileged: true,
      resources: { memory_mb: 256, cpu_millis: 500 },
      secret_env: ["TOKEN"],
    };
    const settings = workloadSettingsFrom(spec, ["TOKEN"]);
    expect(settings.cpus).toBe("0.5");
    const { fields, secrets, kept } = workloadFields(settings);
    expect(fields).toEqual({
      ports: ["127.0.0.1:8080:80", "53/udp"],
      env: { MODE: "fast" },
      volumes: ["data:/data"],
      devices: ["/dev/video0"],
      binds: [],
      privileged: true,
      resources: { memory_mb: 256, cpu_millis: 500 },
    });
    expect(secrets).toEqual({});
    expect(kept).toEqual(["TOKEN"]);
    // Ports in forms the rows do not edit are fine as long as they are the spec's own.
    const docker = workloadOptions("docker");
    expect(workloadProblems(settings, docker, spec.ports).ports).toBeNull();
    expect(workloadProblems(settings, docker).ports).not.toBeNull();
  });

  it("checks only what the kind has", () => {
    const settings = { ...workloadSettingsFrom({}), devices: "/etc/passwd", memory: "x" };
    expect(workloadProblems(settings, workloadOptions("docker"))).toMatchObject({
      devices: expect.any(String),
      limits: expect.any(String),
    });
    expect(Object.values(workloadProblems(settings, workloadOptions("docker_compose")))).toEqual([
      null,
      null,
      null,
      null,
      null,
      null,
    ]);
  });
});
