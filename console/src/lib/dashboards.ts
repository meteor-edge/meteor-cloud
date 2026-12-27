import type {
  Aggregate,
  MetricRef,
  Panel,
  PanelData,
  PanelDevices,
  PanelMetric,
  PanelSeries,
} from "@/api/dashboards";
import { fieldSpec, type MetricSpec } from "@/lib/telemetry";
import { formatNumber } from "@/pages/rules/shared";

/** One line of a chart: its name, its colour slot (1 to 8) and its points. */
export type ChartLine = {
  key: string;
  name: string;
  color: string;
  points: PanelSeries["points"];
};

const AGGREGATES: Record<Aggregate, string> = {
  average: "Average",
  highest: "Highest",
  lowest: "Lowest",
  total: "Total",
};

/** "Total of 12 devices" */
export const combinedName = ({ aggregate, devices }: Pick<PanelMetric, "aggregate" | "devices">) =>
  `${AGGREGATES[aggregate ?? "average"]} of ${devices} ${devices === 1 ? "device" : "devices"}`;

/** Lines that share a unit, so they can share an axis. */
export type ChartGroup = { unit: string; label: string; lines: ChartLine[] };

/** What a panel is called: its title, else the metrics it shows. */
export function panelTitle(panel: Panel, metrics?: PanelMetric[]): string {
  if (panel.title) return panel.title;
  const names = metrics ? metrics.map((m) => m.label) : panel.metrics.map((m) => m.name);
  return names.join(", ");
}

/**
 * Lines by unit: a temperature and a speed never share an axis. A line is named after
 * what tells it apart: its device, its metric, or both.
 */
export function chartGroups(data: PanelData): ChartGroup[] {
  const severalMetrics = data.metrics.length > 1;
  const severalDevices = new Set(data.series.map((s) => s.device_id)).size > 1;
  // A total next to an average: each line says which it is.
  const mixed = new Set(data.metrics.map((m) => m.aggregate)).size > 1;
  const groups = new Map<string, ChartGroup>();
  data.series.forEach((series, index) => {
    const metric = data.metrics[series.metric];
    const device = series.device_name || combinedName(metric);
    const base = metric.base_unit ?? metric.unit;
    const group = groups.get(base) ?? { unit: metric.unit, label: "", lines: [] };
    groups.set(base, group);
    group.lines.push({
      key: `${series.metric}:${series.device_id ?? ""}`,
      name: !severalMetrics
        ? device
        : severalDevices
          ? `${metric.label} · ${device}`
          : mixed && metric.aggregate
            ? `${metric.label} (${metric.aggregate})`
            : metric.label,
      // By place in the whole panel, so a line keeps its colour next to its neighbours.
      color: `var(--series-${(index % 8) + 1})`,
      points: series.points,
    });
    const labels = new Set(group.label ? group.label.split(", ") : []);
    group.label = [...labels.add(metric.label)].join(", ");
  });
  return [...groups.values()];
}

/** Axis and digits that fit all lines of a group. */
export function groupSpec(group: ChartGroup): MetricSpec {
  const points = group.lines.flatMap((line) => line.points);
  const spec = fieldSpec(group.label, { name: group.label, points });
  // One line shows its low-high band; several show averages only, so fit those.
  if (group.lines.length > 1) {
    const averages = points.map((p) => ({ ...p, min: p.avg, max: p.avg }));
    return {
      ...fieldSpec(group.label, { name: group.label, points: averages }),
      unit: group.unit,
    };
  }
  return { ...spec, unit: group.unit };
}

const cell = (value: string | number) => {
  // A leading = + - @ would run as a formula in a spreadsheet.
  const text = typeof value === "string" && /^[=+\-@\t\r]/.test(value) ? `'${value}` : `${value}`;
  return /[",\n\r]/.test(text) ? `"${text.replaceAll('"', '""')}"` : text;
};

/** What the panel shows, as CSV: values per time step, or the newest value per device. */
export function panelCsv(data: PanelData): string {
  const named = (m: PanelMetric) => (m.unit ? `${m.label} (${m.unit})` : m.label);
  const rows: (string | number)[][] = data.rows.length
    ? [
        ["device", ...data.metrics.flatMap((m) => [named(m), `${m.label} time`])],
        ...data.rows.map((row) => [
          row.device_name,
          ...row.values.flatMap((v) => (v ? [v.value, v.at] : ["", ""])),
        ]),
      ]
    : [
        ["time", "device", "metric", "value", "lowest", "highest"],
        ...data.series.flatMap((s) =>
          s.points.map((p) => [
            p.t,
            // Quiet devices count for up to an hour, so the number differs from step to step.
            s.device_name ||
              combinedName({
                ...data.metrics[s.metric],
                devices: p.devices ?? data.metrics[s.metric].devices,
              }),
            named(data.metrics[s.metric]),
            p.avg,
            p.min,
            p.max,
          ]),
        ),
        // A number panel also shows the newest value, with or without a trend.
        ...(data.value
          ? [
              [
                data.value.at,
                data.metrics[0].aggregate
                  ? combinedName(data.metrics[0])
                  : (data.series[0]?.device_name ?? ""),
                named(data.metrics[0]),
                data.value.value,
                "",
                "",
              ],
            ]
          : []),
      ];
  return `${rows.map((row) => row.map(cell).join(",")).join("\r\n")}\r\n`;
}

/** A reading with enough digits to see small values and small changes: 0.004 V, not 0 V. */
export function formatReading(value: number, unit: string): string {
  if (unit === "%" || unit === "B" || unit === "B/s" || Math.abs(value) >= 100) {
    return formatNumber(value, unit);
  }
  const text = String(Number(value.toPrecision(4)));
  return unit ? `${text} ${unit}` : text;
}

/** The server's limits. */
export const MAX_PANELS = 30;
export const MAX_PANEL_DEVICES = 5000;
export const MAX_PANEL_METRICS = 4;

export const metricKey = (m: MetricRef) =>
  `${m.source}:${m.application_id ?? ""}:${m.stream}:${m.name}`;

/** Only what a panel stores: the server refuses labels and counts. */
export const metricRef = (m: MetricRef): MetricRef => ({
  source: m.source,
  application_id: m.application_id,
  stream: m.stream,
  name: m.name,
});

export const DASHBOARD_DEVICE: PanelDevices = {
  mode: "dashboard",
  device_ids: [],
  device_group_id: null,
};

export function newPanel(over: Partial<Panel> = {}): Panel {
  return {
    // Not crypto.randomUUID: browsers offer it over HTTPS only.
    id: `p${Date.now().toString(36)}${Math.random().toString(36).slice(2, 10)}`,
    title: "",
    type: "line",
    metrics: [],
    devices: DASHBOARD_DEVICE,
    combine: false,
    aggregate: null,
    sort: "highest",
    unit: null,
    width: 1,
    ...over,
  };
}

/** One panel per metric, for the devices chosen on the dashboard. */
export function panelsFor(metrics: MetricRef[]): Panel[] {
  return metrics.map((metric) =>
    newPanel({
      metrics: [metricRef(metric)],
      // Disk use is stored once a day, too little for a line.
      type: metric.source === "device" && metric.name.startsWith("disk_") ? "number" : "line",
    }),
  );
}

/** For a group: which devices stand out, then a panel per metric for the group as one. */
export function groupPanels(metrics: MetricRef[]): Panel[] {
  return [
    newPanel({
      title: "Highest first",
      type: "table",
      metrics: metrics.slice(0, MAX_PANEL_METRICS).map(metricRef),
      width: 2,
    }),
    ...panelsFor(metrics),
  ].slice(0, MAX_PANELS);
}

const reading = (name: string): MetricRef => ({
  source: "device",
  application_id: null,
  stream: "",
  name,
});

/** The Device health starter: the fleet's busiest devices, then one device up close. */
export function deviceHealthPanels(): Panel[] {
  const all: PanelDevices = { mode: "all", device_ids: [], device_group_id: null };
  return [
    newPanel({
      title: "Busiest devices",
      type: "table",
      metrics: ["cpu_percent", "memory_percent", "disk_percent"].map(reading),
      devices: all,
    }),
    newPanel({
      title: "CPU of all devices",
      metrics: [reading("cpu_percent")],
      devices: all,
      combine: true,
    }),
    newPanel({
      title: "CPU and memory",
      metrics: ["cpu_percent", "memory_percent"].map(reading),
    }),
    newPanel({ title: "Temperature", metrics: [reading("temperature_c")] }),
  ];
}
