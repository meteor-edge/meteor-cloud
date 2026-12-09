/**
 * Example systemd bundles to download from the upload dialog: a unit with paths relative to the
 * zip, the program it runs, and a README. Upload the zip as it is to try the whole flow.
 */
import type { ZipEntry } from "@/lib/zipWriter";

export type SystemdExampleKind = "bash" | "python";

/** A unit name for an artifact called ``name``: what the examples are named after. */
export function exampleAppName(name: string): string {
  const slug = name
    .toLowerCase()
    .replace(/[^a-z0-9._-]+/g, "-")
    .replace(/^[^a-z0-9]+|[-._]+$/g, "")
    .slice(0, 40);
  return slug && !slug.startsWith("meteorcli") ? slug : "my-app";
}

function unit(app: string, description: string, service: string): string {
  return `[Unit]
Description=${description}
After=network-online.target
Wants=network-online.target

[Service]
# Paths are relative to the zip: MeteorCloud writes the device's paths at upload
# (/opt/meteor/apps/${app}/current/...), and sets WorkingDirectory to that folder.
${service}
Restart=on-failure
RestartSec=5
# Logs: what the program prints (shown in the device's Logs tab). State that must
# survive updates goes in $METEOR_DATA_DIR (/var/lib/${app}), which MeteorCloud sets.

[Install]
WantedBy=multi-user.target
`;
}

function readme(app: string, runs: string): string {
  return `# ${app}

An example systemd bundle for MeteorCloud.

    ${app}.zip
    ├── ${app}.service    the unit: ${runs}
${runs.includes("python") ? "    ├── app/main.py       the program\n" : "    ├── bin/run.sh        the program\n"}    └── README.md

1. Change the program; keep paths in the unit relative to the zip.
2. Logs: just print. What the program prints is its log: MeteorCloud keeps it and shows it in
   the device's Logs tab (journalctl -u ${app}.service on the device), rotated automatically.
3. State that must survive updates (a counter, a database, downloads) goes in
   $METEOR_DATA_DIR (/var/lib/${app}). The program's own folder is replaced each version.
4. Zip it (the files at the top of the zip, or in one folder) and upload it in Artifacts >
   Upload artifact, kind "systemd unit". The review step shows the unit the device gets.
`;
}

/** The files of an example bundle for ``app``. */
export function systemdExample(kind: SystemdExampleKind, app: string): ZipEntry[] {
  if (kind === "python") {
    return [
      {
        path: `${app}.service`,
        content: unit(app, `${app} (Python example)`, "ExecStart=/usr/bin/python3 app/main.py"),
      },
      {
        path: "app/main.py",
        content: `"""Prints a heartbeat every 30 s (its log) and counts them in $METEOR_DATA_DIR (its state)."""

import os
import pathlib
import time

state = pathlib.Path(os.environ.get("METEOR_DATA_DIR", ".")) / "count"
interval = int(os.environ.get("INTERVAL", "30"))
count = int(state.read_text()) if state.exists() else 0

print(f"${app} started; {count} heartbeats so far")
while True:
    count += 1
    state.write_text(str(count))
    print(f"heartbeat {count}")
    time.sleep(interval)
`,
      },
      { path: "README.md", content: readme(app, "ExecStart=/usr/bin/python3 app/main.py") },
    ];
  }
  return [
    { path: `${app}.service`, content: unit(app, `${app} (Bash example)`, "ExecStart=bin/run.sh") },
    {
      path: "bin/run.sh",
      mode: 0o755,
      content: `#!/usr/bin/env bash
# Prints a heartbeat every 30 s (its log) and counts them in $METEOR_DATA_DIR (its state).
set -euo pipefail

STATE="\${METEOR_DATA_DIR:-.}/count"
INTERVAL="\${INTERVAL:-30}"
count="$(cat "$STATE" 2>/dev/null || echo 0)"

echo "${app} started; $count heartbeats so far"
while true; do
  count=$((count + 1))
  echo "$count" > "$STATE"
  echo "heartbeat $count"
  sleep "$INTERVAL"
done
`,
    },
    { path: "README.md", content: readme(app, "ExecStart=bin/run.sh") },
  ];
}
