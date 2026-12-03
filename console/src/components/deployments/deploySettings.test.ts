import { describe, expect, it } from "vitest";

import {
  buildSettings,
  parseKeyValues,
  requiredSecrets,
  settingsForm,
} from "@/components/deployments/deploySettings";

const defaults = { container_name: "web", ports: ["8080:80"], env: { MODE: "slow", N: 1 } };

describe("deploy settings", () => {
  it("sends nothing when the defaults are kept", () => {
    expect(buildSettings("docker", defaults, settingsForm(defaults))).toEqual({
      overrides: {},
      secrets: {},
    });
  });

  it("sends only what changed", () => {
    const form = { ...settingsForm(defaults), env: "MODE=fast\nN=1", secrets: "TOKEN=a=b" };
    expect(buildSettings("docker", defaults, form)).toEqual({
      overrides: { env: { MODE: "fast", N: "1" } },
      secrets: { TOKEN: "a=b" },
    });
  });

  it("starts from earlier overrides", () => {
    const form = settingsForm(defaults, { ports: ["9090:80"], command: "serve" });
    expect(form.ports).toBe("9090:80");
    expect(JSON.parse(form.extra)).toEqual({ command: "serve" });
    expect(buildSettings("docker", defaults, form).overrides).toEqual({
      ports: ["9090:80"],
      command: "serve",
    });
  });

  it("refuses content fields, bad lines and secrets that clash with env", () => {
    expect(() =>
      buildSettings("docker", defaults, { ...settingsForm(defaults), extra: '{"image":"x"}' }),
    ).toThrow(/come from the artifact/);
    expect(() => parseKeyValues("no equals", "Environment")).toThrow(/line 1/);
    expect(() =>
      buildSettings("docker", defaults, { ...settingsForm(defaults), secrets: "MODE=x" }),
    ).toThrow(/environment and in secrets/);
  });

  it("asks for every secret a stack declares", () => {
    const spec = { project_name: "db", secret_env: ["DB_PASSWORD", "API_TOKEN"] };
    expect(requiredSecrets("docker_compose", spec)).toEqual(["DB_PASSWORD", "API_TOKEN"]);
    expect(requiredSecrets("docker", spec)).toEqual([]);
    const form = { ...settingsForm(spec), secrets: "DB_PASSWORD=x" };
    expect(() => buildSettings("docker_compose", spec, form)).toThrow(
      /needs a value for API_TOKEN/,
    );
    expect(buildSettings("docker_compose", spec, form, ["API_TOKEN"]).secrets).toEqual({
      DB_PASSWORD: "x",
    });
  });

  it("ignores ports and secrets for kinds without them", () => {
    const spec = { unit_name: "a.service" };
    const form = { ...settingsForm(spec), ports: "1:1", secrets: "A=1", extra: '{"start":false}' };
    expect(buildSettings("systemd", spec, form)).toEqual({
      overrides: { start: false },
      secrets: {},
    });
  });
});
