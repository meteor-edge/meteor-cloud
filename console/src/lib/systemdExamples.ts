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
# Every bundle unit also gets METEOR_APP_DIR (its files, replaced each version) and
# METEOR_DATA_DIR (/var/lib/${app}, kept across updates and rollbacks).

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
2. Write logs and state to $METEOR_DATA_DIR: it stays across updates.
3. Zip the folder (the files at the top of the zip, or in one folder) and upload it in
   Artifacts > Upload artifact, kind "systemd unit". The review step shows the unit the
   device gets.
4. Deploy it. On the device: journalctl -u ${app}.service, and the data in /var/lib/${app}.
`;
}

/** The files of an example bundle for ``app``. */
export function systemdExample(kind: SystemdExampleKind, app: string): ZipEntry[] {
  if (kind === "python") {
    return [
      {
        path: `${app}.service`,
        content: unit(app, `${app} (Python example)`, "ExecStart=/usr/bin/python3 -u app/main.py"),
      },
      {
        path: "app/main.py",
        content: `"""Writes a heartbeat every 30 s to the journal and to $METEOR_DATA_DIR/heartbeat.log."""

import datetime
import os
import pathlib
import time

data = pathlib.Path(os.environ.get("METEOR_DATA_DIR", "."))
data.mkdir(parents=True, exist_ok=True)
interval = int(os.environ.get("INTERVAL", "30"))

print(f"${app} started, data in {data}", flush=True)
while True:
    line = f"{datetime.datetime.now().isoformat(timespec='seconds')} heartbeat"
    print(line, flush=True)
    with open(data / "heartbeat.log", "a") as log:
        log.write(line + "\\n")
    time.sleep(interval)
`,
      },
      { path: "README.md", content: readme(app, "ExecStart=/usr/bin/python3 -u app/main.py") },
    ];
  }
  return [
    { path: `${app}.service`, content: unit(app, `${app} (Bash example)`, "ExecStart=bin/run.sh") },
    {
      path: "bin/run.sh",
      mode: 0o755,
      content: `#!/usr/bin/env bash
# Writes a heartbeat every 30 s to the journal and to $METEOR_DATA_DIR/heartbeat.log.
set -euo pipefail

DATA="\${METEOR_DATA_DIR:-.}"
INTERVAL="\${INTERVAL:-30}"
mkdir -p "$DATA"

echo "${app} started, data in $DATA"
while true; do
  printf '%s heartbeat\\n' "$(date -Is)" | tee -a "$DATA/heartbeat.log"
  sleep "$INTERVAL"
done
`,
    },
    { path: "README.md", content: readme(app, "ExecStart=bin/run.sh") },
  ];
}
