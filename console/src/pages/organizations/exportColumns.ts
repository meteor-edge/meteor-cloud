import type { ExportColumn } from "@/api/exports";

const COLUMN_TYPES = ["string", "int64", "float64", "bool", "timestamp"];

/** One column per line: `name path [type] [hash]`, e.g. `email user.email string hash`. */
export function parseColumns(text: string): { columns: ExportColumn[]; error: string | null } {
  const columns: ExportColumn[] = [];
  for (const [i, line] of text.split("\n").entries()) {
    const words = line.trim().split(/\s+/).filter(Boolean);
    if (words.length === 0) continue;
    const [name, path, ...rest] = words;
    const hash = rest.includes("hash");
    const type = rest.find((w) => w !== "hash") ?? "string";
    if (!path || !COLUMN_TYPES.includes(type) || rest.length > 2) {
      return {
        columns,
        error: `Line ${i + 1}: write "name path [type] [hash]", type one of ${COLUMN_TYPES.join(", ")}.`,
      };
    }
    columns.push({ name, path, type: type as ExportColumn["type"], hash });
  }
  return { columns, error: null };
}
