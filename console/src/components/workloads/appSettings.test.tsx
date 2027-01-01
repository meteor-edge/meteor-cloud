import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { describe, expect, it, vi } from "vitest";

import type { AppSetting } from "@/api/fleet";
import { suggestedEndpointPort } from "@/components/deployments/ports";
import { AppSettingsFields } from "@/components/workloads/AppSettingsFields";
import {
  setSettingValue,
  settingsProblem,
  withPageDefaults,
  withSettingDefaults,
} from "@/components/workloads/appSettings";
import { WorkloadSettingsFields } from "@/components/workloads/WorkloadSettingsFields";
import { workloadSettingsFrom } from "@/components/workloads/workloadSettings";

function setting(name: string, change: Partial<AppSetting> = {}): AppSetting {
  return {
    name,
    label: name,
    type: "text",
    help: "",
    required: false,
    default: null,
    options: [],
    ...change,
  };
}

const values = (settings: ReturnType<typeof workloadSettingsFrom>) =>
  Object.fromEntries(settings.env.map((row) => [row.key, row.value]));

describe("labelled settings", () => {
  it("start from the page's default, unless an earlier Deploy chose a value", () => {
    const form = workloadSettingsFrom({ env: { TZ: "UTC" } });
    const questions = [setting("TZ", { default: "Europe/Berlin" })];
    expect(values(withSettingDefaults(form, questions))).toEqual({ TZ: "Europe/Berlin" });
    expect(values(withSettingDefaults(form, questions, { TZ: "UTC" }))).toEqual({ TZ: "UTC" });
  });

  it("count an unset switch as off and drop a readable password", () => {
    const form = workloadSettingsFrom({ env: { PASSWORD: "old" } });
    const questions = [
      setting("DEBUG", { type: "switch", required: true }),
      setting("PASSWORD", { type: "password", required: true }),
    ];
    const started = withSettingDefaults(form, questions);
    expect(values(started)).toEqual({ DEBUG: "false" });
    expect(settingsProblem(started, questions)).toBe("PASSWORD: enter a value.");
    const kept = workloadSettingsFrom({}, ["PASSWORD"]);
    expect(settingsProblem(withSettingDefaults(kept, questions), questions)).toBeNull();
  });

  it("leave out an emptied value and refuse text for a number", () => {
    const port = setting("PORT", { type: "number" });
    const typed = setSettingValue(workloadSettingsFrom({}), port, "8o");
    expect(settingsProblem(typed, [port])).toBe("PORT: enter a number.");
    expect(setSettingValue(typed, port, "").env).toEqual([]);
  });

  it("give the spec their defaults, without passwords that are optional", () => {
    const spec = { env: { TZ: "UTC", A: "1" }, secret_env: ["PIN", "KEY", "OTHER"] };
    const questions = [
      setting("TZ", { default: "Europe/Berlin" }),
      setting("PIN", { type: "password" }),
      setting("KEY", { type: "password", required: true }),
    ];
    expect(withPageDefaults(spec, questions)).toEqual({
      env: { TZ: "Europe/Berlin", A: "1" },
      secret_env: ["KEY", "OTHER"],
    });
  });

  it("let an optional stored password be removed", async () => {
    const changed = vi.fn();
    const value = workloadSettingsFrom({}, ["PIN", "KEY"]);
    render(
      <AppSettingsFields
        settings={[
          setting("PIN", { type: "password" }),
          setting("KEY", { type: "password", required: true }),
        ]}
        idPrefix="t"
        value={value}
        onChange={changed}
      />,
    );
    await userEvent.click(screen.getByRole("button", { name: /^Remove the stored value/ }));
    expect(changed.mock.calls[0][0].env.map((row: { key: string }) => row.key)).toEqual(["KEY"]);
  });

  it("keep a variable that is set twice in view", () => {
    const value = workloadSettingsFrom({ env: { DB: "x" } });
    render(
      <WorkloadSettingsFields
        kind="docker"
        idPrefix="t"
        value={{ ...value, env: [...value.env, { ...value.env[0], value: "y" }] }}
        onChange={() => {}}
        askedElsewhere={["DB"]}
      />,
    );
    expect(screen.getAllByDisplayValue("DB")).toHaveLength(2);
  });

  it("do not take away a variable whose name is still being typed", async () => {
    function Form() {
      const [value, setValue] = useState(workloadSettingsFrom({ env: { DB: "x" } }));
      return (
        <WorkloadSettingsFields
          kind="docker"
          idPrefix="t"
          value={value}
          onChange={setValue}
          askedElsewhere={["DB"]}
        />
      );
    }
    const user = userEvent.setup();
    render(<Form />);
    expect(screen.queryByDisplayValue("DB")).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Add variable" }));
    await user.type(screen.getByLabelText("Variable 2 name"), "DB_HOST");
    expect(screen.getByLabelText("Variable 2 name")).toHaveValue("DB_HOST");
  });
});

describe("suggestedEndpointPort", () => {
  const stack = {
    kind: "docker_compose" as const,
    spec: {
      services: [
        { name: "db", ports: ["5432:5432"] },
        { name: "web", ports: ["8080:80"] },
      ],
    },
  };

  it("is the web page's port, and no other when that one is not mapped", () => {
    expect(suggestedEndpointPort(stack)).toBe("5432");
    expect(suggestedEndpointPort(stack, { port: 80, service: "web" })).toBe("8080");
    expect(suggestedEndpointPort(stack, { port: 81, service: "web" })).toBe("");
  });
});
