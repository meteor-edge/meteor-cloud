import { useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";

import { listDeviceGroups, listDevices } from "@/api/fleet";
import { DevicePicker } from "@/components/fleet/DevicePicker";

/** A device chosen for an install, by id, with its name to show. */
export type HubTarget = {
  id: string;
  name: string;
  /** The group it was added with ("Add all devices of a group"). */
  groupId?: string;
};

/** How many devices one install can go to (the preview takes at most this many). */
export const MAX_TARGETS = 200;

const selectClass = "h-10 w-full rounded-md border border-border bg-background px-3 text-sm";

type Props = {
  token: string;
  organizationId: string;
  selected: HubTarget[];
  onChange: (targets: HubTarget[]) => void;
};

/** Pick devices for an install: search and tick them, or add every device of a group. */
export function HubDevicePicker({ token, organizationId, selected, onChange }: Props) {
  const [problem, setProblem] = useState<string | null>(null);
  const [adding, setAdding] = useState(false);
  // What is chosen now: it can change while a group loads.
  const chosenNow = useRef(selected);
  chosenNow.current = selected;

  const groups = useQuery({
    queryKey: ["device-groups", organizationId, token],
    queryFn: () => listDeviceGroups(token, organizationId),
  });

  function choose(targets: HubTarget[]) {
    if (targets.length > MAX_TARGETS) {
      setProblem(`One install goes to at most ${MAX_TARGETS} devices.`);
      return;
    }
    setProblem(null);
    onChange(targets);
  }

  function pick(ids: string[], loaded: HubTarget[]) {
    const known = new Map([...loaded, ...selected].map((target) => [target.id, target]));
    choose(
      ids.map((id) => {
        const { name = "", groupId } = known.get(id) ?? {};
        return { id, name, ...(groupId ? { groupId } : {}) };
      }),
    );
  }

  async function addGroup(groupId: string) {
    if (!groupId) return;
    setAdding(true);
    try {
      const found = new Map<string, HubTarget>();
      let total = 0;
      // The device list gives 100 a page; a group bigger than one install is refused by choose().
      for (let page = 1; found.size <= MAX_TARGETS; page += 1) {
        const result = await listDevices(token, organizationId, {
          device_group_id: groupId,
          page,
          page_size: 100,
          sort: "name",
          order: "asc",
        });
        for (const { id, name } of result.items) found.set(id, { id, name, groupId });
        total = result.total;
        if (page * 100 >= total || result.items.length === 0) break;
      }
      if (total === 0) setProblem("That group has no devices.");
      else if (found.size < total && found.size <= MAX_TARGETS) {
        // Renamed or added devices move between pages: one may be missing.
        setProblem("The group changed while it was loading. Add it again.");
      } else {
        const now = chosenNow.current;
        const chosen = new Set(now.map((target) => target.id));
        choose([
          // Ticked before: they count as devices of the group too.
          ...now.map((target) => found.get(target.id) ?? target),
          ...[...found.values()].filter((target) => !chosen.has(target.id)),
        ]);
      }
    } catch {
      setProblem("The group's devices could not be loaded.");
    } finally {
      setAdding(false);
    }
  }

  return (
    <fieldset className="space-y-2">
      <legend className="text-sm font-medium">Devices</legend>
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
      <DevicePicker
        token={token}
        organizationId={organizationId}
        label="Find a device"
        value={selected.map((target) => target.id)}
        names={new Map(selected.map((target) => [target.id, target.name]))}
        onChange={pick}
      />
      {problem && <p className="text-sm text-muted-foreground">{problem}</p>}
    </fieldset>
  );
}
