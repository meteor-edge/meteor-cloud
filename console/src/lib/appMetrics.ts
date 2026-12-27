import type { AppMetric, AppStream } from "@/api/fleet/appTelemetry";

/** One metric of one application on the device. */
export type AppMetricRow = AppMetric & {
  key: string;
  stream: AppStream;
  /** What tells it apart from another metric of the app with the same label, or "". */
  note: string;
};

export type AppGroup = {
  id: string;
  /** What the app is called; a removed app by the name it sent with. */
  name: string;
  removed: boolean;
  lastSeen: string;
  streams: AppStream[];
  rows: AppMetricRow[];
  /** Fields the server left out. */
  more: number;
};

const REMOVED = "Removed app";

/** The device's streams as one group per app, by name, so that new data moves nothing. */
export function appGroups(streams: AppStream[]): AppGroup[] {
  const groups = new Map<string, AppGroup>();
  for (const stream of streams) {
    const removed = stream.application_name === REMOVED;
    const group = groups.get(stream.application_id) ?? {
      id: stream.application_id,
      name: removed && stream.application ? stream.application : stream.application_name,
      removed,
      lastSeen: stream.last_seen,
      streams: [],
      rows: [],
      more: 0,
    };
    groups.set(stream.application_id, group);
    group.streams.push(stream);
    group.more += stream.more_fields;
    if (stream.last_seen > group.lastSeen) group.lastSeen = stream.last_seen;
    // An older control plane names only the fields.
    const metrics =
      stream.metrics ??
      stream.fields.map((name) => ({ name, label: name, unit: "", value: null, at: null }));
    for (const metric of metrics) {
      const key = `${stream.application_id}/${stream.stream}/${metric.name}`;
      group.rows.push({ ...metric, key, stream, note: "" });
    }
  }
  for (const group of groups.values()) {
    group.streams.sort((a, b) => a.stream.localeCompare(b.stream));
    const byLabel = new Map<string, AppMetricRow[]>();
    for (const row of group.rows) {
      const same = byLabel.get(row.label);
      if (same) same.push(row);
      else byLabel.set(row.label, [row]);
    }
    for (const row of group.rows) {
      const twins = byLabel.get(row.label)!.filter((other) => other !== row);
      row.note = [
        twins.some((other) => other.stream === row.stream) && row.name,
        twins.some((other) => other.stream !== row.stream) && row.stream.stream,
      ]
        .filter(Boolean)
        .join(" · ");
    }
    group.rows.sort(
      (a, b) =>
        a.label.localeCompare(b.label) ||
        a.stream.stream.localeCompare(b.stream.stream) ||
        a.name.localeCompare(b.name),
    );
  }
  return [...groups.values()].sort(
    (a, b) =>
      Number(a.removed) - Number(b.removed) ||
      a.name.localeCompare(b.name) ||
      a.id.localeCompare(b.id),
  );
}

const plain = (text: string) => text.toLowerCase().replaceAll("_", " ");

/** The metrics in which every word of the search appears: name, stream, app or unit. */
export function searchGroups(groups: AppGroup[], search: string): AppGroup[] {
  const words = plain(search).split(/\s+/).filter(Boolean);
  if (!words.length) return groups;
  return groups
    .map((group) => ({
      ...group,
      rows: group.rows.filter((row) => {
        const text = plain(
          `${row.label} ${row.name} ${row.unit} ${row.stream.stream} ${group.name}`,
        );
        return words.every((word) => text.includes(word));
      }),
    }))
    .filter((group) => group.rows.length > 0);
}
