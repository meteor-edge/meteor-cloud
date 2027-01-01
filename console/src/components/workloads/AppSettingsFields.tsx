import type { AppSetting } from "@/api/fleet";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { isStored, setSettingValue, settingValue } from "@/components/workloads/appSettings";
import type { WorkloadSettings } from "@/components/workloads/workloadSettings";

/** The questions of an app: its labelled settings, instead of variable names. */
export function AppSettingsFields({
  settings,
  idPrefix,
  value,
  onChange,
}: {
  settings: AppSetting[];
  idPrefix: string;
  value: WorkloadSettings;
  onChange: (next: WorkloadSettings) => void;
}) {
  return (
    <div className="space-y-4">
      {settings.map((setting) => {
        const id = `${idPrefix}-setting-${setting.name}`;
        const current = settingValue(value, setting.name);
        const set = (next: string) => onChange(setSettingValue(value, setting, next));
        const help = setting.help && (
          <p id={`${id}-help`} className="text-xs text-muted-foreground">
            {setting.help}
          </p>
        );
        const describedBy = setting.help ? `${id}-help` : undefined;
        if (setting.type === "switch") {
          return (
            <div key={setting.name} className="flex items-start gap-2">
              <input
                id={id}
                type="checkbox"
                className="mt-1"
                aria-describedby={describedBy}
                checked={current === "true"}
                onChange={(event) => set(event.target.checked ? "true" : "false")}
              />
              <div>
                <Label htmlFor={id}>{setting.label}</Label>
                {help}
              </div>
            </div>
          );
        }
        return (
          <div key={setting.name} className="space-y-1">
            <Label htmlFor={id}>
              {setting.label}
              {setting.required && <span aria-hidden="true"> *</span>}
            </Label>
            {setting.type === "choice" ? (
              <select
                id={id}
                className="h-10 w-full rounded-md border border-border bg-background px-3 text-sm"
                aria-describedby={describedBy}
                required={setting.required}
                value={current}
                onChange={(event) => set(event.target.value)}
              >
                <option value="">Choose…</option>
                {/* A value of an earlier Deploy that is no option any more stays visible. */}
                {current && !setting.options.some((option) => option.value === current) && (
                  <option value={current}>{current}</option>
                )}
                {setting.options.map((option) => (
                  <option key={option.value} value={option.value}>
                    {option.label || option.value}
                  </option>
                ))}
              </select>
            ) : (
              <Input
                id={id}
                type={setting.type === "password" ? "password" : "text"}
                inputMode={setting.type === "number" ? "decimal" : undefined}
                autoComplete={setting.type === "password" ? "new-password" : "off"}
                aria-describedby={describedBy}
                required={setting.required}
                placeholder={
                  isStored(value, setting.name) ? "Unchanged (type to replace)" : undefined
                }
                value={current}
                onChange={(event) => set(event.target.value)}
              />
            )}
            {help}
            {isStored(value, setting.name) && !setting.required && (
              <button
                type="button"
                className="text-xs text-link hover:underline"
                aria-label={`Remove the stored value of ${setting.label}`}
                onClick={() =>
                  onChange({ ...value, env: value.env.filter((row) => row.key !== setting.name) })
                }
              >
                Remove the stored value
              </button>
            )}
          </div>
        );
      })}
    </div>
  );
}
