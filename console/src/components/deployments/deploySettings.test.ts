import { describe, expect, it } from "vitest";

import {
  buildSettings,
  requiredSecrets,
  settingsForm,
  type SettingsForm,
} from "@/components/deployments/deploySettings";

const defaults = { container_name: "web", ports: ["8080:80"], env: { MODE: "slow", N: 1 } };

function withEnv(form: SettingsForm, key: string, value: string, secret = false): SettingsForm {
  const others = form.workload.env.filter((row) => row.key !== key);
  return { ...form, workload: { ...form.workload, env: [...others, { key, value, secret }] } };
}

describe("deploy settings", () => {
  it("sends nothing when the defaults are kept", () => {
    expect(buildSettings("docker", defaults, settingsForm("docker", defaults))).toEqual({
      overrides: {},
      secrets: {},
    });
  });

  it("sends only what changed", () => {
    let form = withEnv(settingsForm("docker", defaults), "MODE", "fast");
    form = withEnv(form, "TOKEN", "a=b", true);
    expect(buildSettings("docker", defaults, form)).toEqual({
      overrides: { env: { N: "1", MODE: "fast" } },
      secrets: { TOKEN: "a=b" },
    });
  });

  it("sends device access, volumes and limits of a single container", () => {
    const form = settingsForm("docker", defaults);
    form.workload = {
      ...form.workload,
      volumes: "data:/data",
      devices: "/dev/video0",
      binds: "/run/udev:/run/udev:ro",
      privileged: true,
      memory: "256",
      cpus: "0.5",
    };
    expect(buildSettings("docker", defaults, form).overrides).toEqual({
      volumes: ["data:/data"],
      devices: ["/dev/video0"],
      binds: ["/run/udev:/run/udev:ro"],
      privileged: true,
      resources: { memory_mb: 256, cpu_millis: 500 },
    });
  });

  it("can turn off what the artifact sets", () => {
    const spec = { ...defaults, privileged: true, resources: { memory_mb: 128 } };
    const form = settingsForm("docker", spec);
    expect(form.workload.privileged).toBe(true);
    expect(form.workload.memory).toBe("128");
    form.workload = { ...form.workload, privileged: false, memory: "" };
    expect(buildSettings("docker", spec, form).overrides).toEqual({
      privileged: false,
      resources: null,
    });
  });

  it("starts from earlier overrides", () => {
    const form = settingsForm("docker", defaults, { ports: ["9090:80"], command: "serve" });
    expect(form.workload.ports).toEqual([{ host: "9090", container: "80" }]);
    expect(JSON.parse(form.extra)).toEqual({ command: "serve" });
    expect(buildSettings("docker", defaults, form).overrides).toEqual({
      ports: ["9090:80"],
      command: "serve",
    });
  });

  it("refuses content fields, fields set twice and bad values", () => {
    const form = settingsForm("docker", defaults);
    expect(() => buildSettings("docker", defaults, { ...form, extra: '{"image":"x"}' })).toThrow(
      /come from the artifact/,
    );
    expect(() => buildSettings("docker", defaults, { ...form, extra: '{"volumes":[]}' })).toThrow(
      /in the fields above/,
    );
    expect(() => buildSettings("docker", defaults, withEnv(form, "MODE", "x", true))).not.toThrow();
    const both = { ...form, workload: { ...form.workload, env: [...form.workload.env] } };
    both.workload.env.push({ key: "MODE", value: "x", secret: true });
    expect(() => buildSettings("docker", defaults, both)).toThrow(/MODE is set twice/);
    const badPort = {
      ...form,
      workload: { ...form.workload, ports: [{ host: "0", container: "80" }] },
    };
    expect(() => buildSettings("docker", defaults, badPort)).toThrow(/Ports are 1 to 65535/);
  });

  it("asks for every secret a stack declares, and reuses earlier ones", () => {
    const spec = { project_name: "db", secret_env: ["DB_PASSWORD", "API_TOKEN"] };
    expect(requiredSecrets("docker_compose", spec)).toEqual(["DB_PASSWORD", "API_TOKEN"]);
    expect(requiredSecrets("docker", spec)).toEqual([]);
    const fresh = withEnv(settingsForm("docker_compose", spec), "DB_PASSWORD", "x", true);
    expect(() => buildSettings("docker_compose", spec, fresh)).toThrow(
      /needs a secret value for API_TOKEN/,
    );
    const reused = withEnv(
      settingsForm("docker_compose", spec, {}, ["API_TOKEN"]),
      "DB_PASSWORD",
      "x",
      true,
    );
    expect(reused.workload.env.find((row) => row.key === "API_TOKEN")?.stored).toBe(true);
    expect(buildSettings("docker_compose", spec, reused).secrets).toEqual({ DB_PASSWORD: "x" });
  });

  it("gives a stack no container fields", () => {
    const spec = { project_name: "db", env: { A: "1" } };
    const form = settingsForm("docker_compose", spec, { volumes: ["x:/x"] });
    expect(JSON.parse(form.extra)).toEqual({ volumes: ["x:/x"] });
    form.workload = { ...form.workload, privileged: true, memory: "64" };
    expect(buildSettings("docker_compose", spec, form).overrides).toEqual({ volumes: ["x:/x"] });
  });

  it("binds a container to an application", () => {
    const form = settingsForm("docker", defaults);
    expect(form.application).toBe("");
    form.application = "sample-python-env";
    expect(buildSettings("docker", defaults, form).overrides).toEqual({
      meteorcloud: { application: "sample-python-env", environment: "production" },
    });
    const bound = { ...defaults, meteorcloud: { application: "meter", environment: "production" } };
    expect(settingsForm("docker", bound).application).toBe("meter");
    expect(buildSettings("docker", bound, settingsForm("docker", bound)).overrides).toEqual({});
  });

  it("keeps systemd overrides the form does not edit", () => {
    const spec = { unit_name: "a.service" };
    const form = { ...settingsForm("systemd", spec), extra: '{"start":false}' };
    form.workload = { ...form.workload, ports: [{ host: "1", container: "1" }] };
    expect(buildSettings("systemd", spec, withEnv(form, "A", "1", true))).toEqual({
      overrides: { start: false },
      secrets: {},
    });
  });
});
