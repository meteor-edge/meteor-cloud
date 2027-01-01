import type { AppPage, AppSetting, AppWeb } from "@/api/fleet";
import type { EnvRow, WorkloadSettings } from "@/components/workloads/workloadSettings";

/**
 * The labelled settings of an app (its page) on top of the environment rows of the Deploy form:
 * each one asks for the row with its name, so both ways of editing hold the same values.
 */
function rowOf(settings: WorkloadSettings, name: string): EnvRow | undefined {
  return settings.env.find((row) => row.key === name);
}

export function settingValue(settings: WorkloadSettings, name: string): string {
  return rowOf(settings, name)?.value ?? "";
}

/** A password an earlier Deploy has: it stays while the field is empty. */
export function isStored(settings: WorkloadSettings, name: string): boolean {
  return rowOf(settings, name)?.stored === true;
}

/** An emptied setting is left out, so the app uses its own default. */
export function setSettingValue(
  settings: WorkloadSettings,
  setting: AppSetting,
  value: string,
): WorkloadSettings {
  const row = rowOf(settings, setting.name);
  if (!row) {
    if (!value) return settings;
    const added = { key: setting.name, value, secret: setting.type === "password" };
    return { ...settings, env: [...settings.env, added] };
  }
  return {
    ...settings,
    env:
      value || row.stored
        ? settings.env.map((other) =>
            other === row
              ? { ...row, value, secret: row.stored ? row.secret : setting.type === "password" }
              : other,
          )
        : settings.env.filter((other) => other !== row),
  };
}

/**
 * The form's start. A setting's default wins over the value the artifact has for the variable
 * (as on the server), but not over one an earlier Deploy gave (chosen). An unset switch is off,
 * as it looks, and a password never starts with a readable value.
 */
export function withSettingDefaults(
  settings: WorkloadSettings,
  questions: AppSetting[],
  chosen: Record<string, unknown> = {},
): WorkloadSettings {
  let next = settings;
  for (const setting of questions) {
    const row = rowOf(next, setting.name);
    if (row && !row.secret && setting.type === "password") {
      next = { ...next, env: next.env.filter((other) => other !== row) };
    } else if (row?.stored || Object.hasOwn(chosen, setting.name)) {
      continue;
    } else if (setting.default !== null) {
      next = setSettingValue(next, setting, setting.default);
    } else if (!row && setting.type === "switch") {
      next = setSettingValue(next, setting, "false");
    }
  }
  return next;
}

/**
 * What a Deploy without own values gets on the server (required_secrets and setting_defaults):
 * the spec with the page's defaults, and without passwords the page says are optional.
 */
export function withPageDefaults(
  spec: Record<string, unknown>,
  questions: AppSetting[],
): Record<string, unknown> {
  if (questions.length === 0) return spec;
  const defaults = questions.flatMap(({ name, default: value }) => (value ? [[name, value]] : []));
  const optional = new Set(
    questions.filter((item) => item.type === "password" && !item.required).map((item) => item.name),
  );
  return {
    ...spec,
    secret_env: Array.isArray(spec.secret_env)
      ? spec.secret_env.filter((name) => !optional.has(name))
      : spec.secret_env,
    env: { ...(spec.env as Record<string, string> | undefined), ...Object.fromEntries(defaults) },
  };
}

/** The first answer that is missing or not a number, in words. */
export function settingsProblem(
  settings: WorkloadSettings,
  questions: AppSetting[],
): string | null {
  for (const setting of questions) {
    const value = settingValue(settings, setting.name).trim();
    if (!value && setting.required && !isStored(settings, setting.name))
      return `${setting.label}: enter a value.`;
    if (value && setting.type === "number" && !/^-?\d+(\.\d+)?$/.test(value))
      return `${setting.label}: enter a number.`;
  }
  return null;
}

/** Variables of a spec that have no label yet: a container's environment, a stack's ${NAME}s. */
export function unlabelledVariables(
  spec: Record<string, unknown> | null,
  questions: AppSetting[],
): string[] {
  const names = new Set<string>([
    ...Object.keys((spec?.env as Record<string, string> | undefined) ?? {}),
    ...((spec?.secret_env as string[] | undefined) ?? []),
  ]);
  if (Array.isArray(spec?.services)) {
    const used = new Set<string>();
    const reference = /(?<!\$)\$(?:\{([A-Za-z_][A-Za-z0-9_]*)|([A-Za-z_][A-Za-z0-9_]*))/g;
    for (const match of JSON.stringify(spec.services).matchAll(reference))
      used.add(match[1] ?? match[2]);
    // A variable that no service reads would do nothing.
    for (const name of [...names]) if (!used.has(name)) names.delete(name);
    for (const name of used) names.add(name);
  }
  for (const setting of questions) names.delete(setting.name);
  return [...names].sort();
}

export const EMPTY_PAGE: AppPage = { summary: "", readme: "", icon: null, web: null, settings: [] };

export function isEmptyPage(page: AppPage): boolean {
  return !page.summary && !page.readme && !page.icon && !page.web && page.settings.length === 0;
}

/** The SVG as an image address; scripts in an SVG never run inside an <img>. */
export function iconAddress(svg: string): string {
  return `data:image/svg+xml;utf8,${encodeURIComponent(svg)}`;
}

export function webText(web: AppWeb): string {
  return web.service ? `Port ${web.port} of ${web.service}` : `Port ${web.port}`;
}
