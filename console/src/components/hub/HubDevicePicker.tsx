import { useState } from "react";
import { useQuery } from "@tanstack/react-query";

import { listDeviceGroups, listDevices } from "@/api/fleet";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

/** A device chosen for an install, by id, with its name to show. */
export type HubTarget = { id: string; name: string };

/** How many devices one install can go to (the preview takes at most this many). */
export const MAX_TARGETS = 200;

const selectClass = "h-10 w-full rounded-md border border-border bg-background px-3 text-sm";

type Props = {
  token: string;
  organizationId: string;
  selected: HubTarget[];
  onChange: (targets: HubTarget[]) => void;
};

/** Pick devices for an install: search by name and tick them, or add every device of a group. */
export function HubDevicePicker({ token, organizationId, selected, onChange }: Props) {
  const [search, setSearch] = useState("");
  const [problem, setProblem] = useState<string | null>(null);
  const [adding, setAdding] = useState(false);
  const chosen = new Set(selected.map((target) => target.id));

  const devices = useQuery({
    queryKey: ["devices", organizationId, "hub-install", search, token],
    queryFn: () =>
      listDevices(token, organizationId, {
        page_size: 100,
        sort: "name",
        order: "asc",
        search: search.trim() || undefined,
      }),
  });
  const groups = useQuery({
    queryKey: ["device-groups", organizationId, token],
    queryFn: () => listDeviceGroups(token, organizationId),
  });

  function add(targets: HubTarget[]) {
    const next = [...selected];
    for (const target of targets) {
      if (!chosen.has(target.id)) {
        chosen.add(target.id);
        next.push(target);
      }
    }
    if (next.length > MAX_TARGETS) {
      setProblem(`One install goes to at most ${MAX_TARGETS} devices.`);
      return;
    }
    setProblem(null);
    onChange(next);
  }

  function toggle(target: HubTarget, on: boolean) {
    if (on) add([target]);
    else onChange(selected.filter((item) => item.id !== target.id));
  }

  async function addGroup(groupId: string) {
    if (!groupId) return;
    setAdding(true);
    try {
      const found: HubTarget[] = [];
      // The device list gives 100 a page; a group bigger than one install is refused by add().
      for (let page = 1; found.length <= MAX_TARGETS; page += 1) {
        const result = await listDevices(token, organizationId, {
          device_group_id: groupId,
          page,
          page_size: 100,
          sort: "name",
          order: "asc",
        });
        found.push(...result.items.map((item) => ({ id: item.id, name: item.name })));
        if (found.length >= result.total || result.items.length === 0) break;
      }
      if (found.length === 0) setProblem("That group has no devices.");
      else add(found);
    } catch {
      setProblem("The group's devices could not be loaded.");
    } finally {
      setAdding(false);
    }
  }

  const shown = devices.data?.items ?? [];
  const more = (devices.data?.total ?? 0) - shown.length;

  return (
    <fieldset className="space-y-2">
      <legend className="text-sm font-medium">Devices</legend>
      <div className="grid gap-2 sm:grid-cols-2">
        <Input
          aria-label="Find a device"
          placeholder="Find a device by name"
          value={search}
          onChange={(event) => setSearch(event.target.value)}
        />
        {(groups.data?.length ?? 0) > 0 && (
          <select
            aria-label="Add a group"
            className={selectClass}
            value=""
            disabled={adding}
            onChange={(event) => void addGroup(event.target.value)}
          >
            <option value="">{adding ? "Adding..." : "Add all devices of a group"}</option>
            {groups.data?.map((group) => (
              <option key={group.id} value={group.id}>
                {group.name} ({group.device_count})
              </option>
            ))}
          </select>
        )}
      </div>
      <div className="max-h-56 overflow-y-auto rounded-md border border-border p-2">
        {shown.length === 0 ? (
          <p className="p-1 text-sm text-muted-foreground">
            {devices.isLoading ? "Loading devices..." : "No device matches."}
          </p>
        ) : (
          <ul className="space-y-1">
            {shown.map((item) => (
              <li key={item.id}>
                <label className="flex items-center gap-2 rounded px-1 py-0.5 text-sm hover:bg-muted">
                  <input
                    type="checkbox"
                    checked={chosen.has(item.id)}
                    onChange={(event) =>
                      toggle({ id: item.id, name: item.name }, event.target.checked)
                    }
                  />
                  {item.name}
                </label>
              </li>
            ))}
          </ul>
        )}
        {more > 0 && (
          <p className="p-1 text-xs text-muted-foreground">
            {more} more: type part of a name to find them.
          </p>
        )}
      </div>
      {selected.length > 0 && (
        <div className="space-y-1">
          <div className="flex items-center justify-between">
            <Label>
              {selected.length === 1 ? "1 device chosen" : `${selected.length} devices chosen`}
            </Label>
            <Button type="button" variant="ghost" size="sm" onClick={() => onChange([])}>
              Clear
            </Button>
          </div>
          <ul className="flex flex-wrap gap-1">
            {selected.map((target) => (
              <li
                key={target.id}
                className="flex items-center gap-1 rounded-full border border-border px-2 py-0.5 text-xs"
              >
                {target.name}
                <button
                  type="button"
                  aria-label={`Remove ${target.name}`}
                  className="text-muted-foreground hover:text-foreground"
                  onClick={() => toggle(target, false)}
                >
                  ✕
                </button>
              </li>
            ))}
          </ul>
        </div>
      )}
      {problem && <p className="text-sm text-muted-foreground">{problem}</p>}
    </fieldset>
  );
}
