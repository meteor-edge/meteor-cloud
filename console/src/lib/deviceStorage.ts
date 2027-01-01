/** What uses a device's disks, from its storage_* metrics. */

export type StorageRow = { label: string; bytes: number };
export type StorageDisk = { name: string; total: number; free: number; rows: StorageRow[] };

type Metrics = Record<string, unknown>;

const SYSTEM_ROWS = {
  storage_system_logs_bytes: "System logs",
  storage_agent_bytes: "MeteorCloud files",
};

const DOCKER_ROWS = {
  storage_images_bytes: "Docker images",
  storage_volumes_bytes: "App data (volumes)",
  storage_containers_bytes: "Files inside containers",
  storage_container_logs_bytes: "App logs",
  storage_build_cache_bytes: "Docker build cache",
};

function bytes(metrics: Metrics, key: string): number | null {
  const value = metrics[key];
  return typeof value === "number" && value >= 0 ? value : null;
}

/** One disk: its known rows, biggest first, and the rest as "Everything else". */
function disk(
  name: string,
  total: number,
  free: number,
  labels: Record<string, string>,
  metrics: Metrics,
): StorageDisk {
  const rows = Object.entries(labels)
    .map(([key, label]) => ({ label, bytes: bytes(metrics, key) ?? 0 }))
    .filter((row) => row.bytes > 0)
    .sort((a, b) => b.bytes - a.bytes);
  const other = total - free - rows.reduce((sum, row) => sum + row.bytes, 0);
  if (other > 0) {
    rows.push({ label: "Everything else", bytes: other });
  }
  return { name, total, free, rows };
}

/** The device's disks; none when its agent does not measure them. */
export function deviceStorage(metrics: Metrics | null): StorageDisk[] {
  const total = metrics && bytes(metrics, "disk_total_bytes");
  const used = metrics && bytes(metrics, "disk_used_bytes");
  const measured = metrics && Object.keys(metrics).some((key) => key.startsWith("storage_"));
  if (!total || used == null || !measured) {
    return [];
  }
  const dockerTotal = bytes(metrics, "docker_disk_total_bytes");
  const dockerFree = bytes(metrics, "docker_disk_free_bytes");
  if (dockerTotal && dockerFree != null) {
    return [
      disk("System disk", total, total - used, SYSTEM_ROWS, metrics),
      disk("Docker disk", dockerTotal, dockerFree, DOCKER_ROWS, metrics),
    ];
  }
  return [disk("Disk", total, total - used, { ...SYSTEM_ROWS, ...DOCKER_ROWS }, metrics)];
}
