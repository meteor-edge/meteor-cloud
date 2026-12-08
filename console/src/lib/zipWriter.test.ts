import { describe, expect, it } from "vitest";

import { exampleAppName, systemdExample } from "@/lib/systemdExamples";
import { buildZip, crc32 } from "@/lib/zipWriter";

/** Names, modes and contents from a zip's central directory (stored entries only). */
function readZip(bytes: Uint8Array) {
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  const end = bytes.length - 22;
  expect(view.getUint32(end, true)).toBe(0x06054b50);
  const count = view.getUint16(end + 10, true);
  let at = view.getUint32(end + 16, true);
  const decoder = new TextDecoder();
  const entries = [];
  for (let i = 0; i < count; i++) {
    expect(view.getUint32(at, true)).toBe(0x02014b50);
    const size = view.getUint32(at + 24, true);
    const nameLength = view.getUint16(at + 28, true);
    const mode = view.getUint32(at + 38, true) >>> 16;
    const local = view.getUint32(at + 42, true);
    const name = decoder.decode(bytes.subarray(at + 46, at + 46 + nameLength));
    const start = local + 30 + view.getUint16(local + 26, true);
    const data = bytes.subarray(start, start + size);
    expect(view.getUint32(local + 14, true)).toBe(crc32(data));
    entries.push({ name, mode, text: decoder.decode(data) });
    at += 46 + nameLength;
  }
  return entries;
}

describe("buildZip", () => {
  it("computes the zip CRC-32", () => {
    expect(crc32(new TextEncoder().encode("hello"))).toBe(0x3610a686);
  });

  it("writes stored entries with their Unix modes", () => {
    const entries = readZip(
      buildZip([
        { path: "a.service", content: "[Service]\n" },
        { path: "bin/run.sh", content: "#!/bin/sh\n", mode: 0o755 },
      ]),
    );
    expect(entries).toEqual([
      { name: "a.service", mode: 0o100644, text: "[Service]\n" },
      { name: "bin/run.sh", mode: 0o100755, text: "#!/bin/sh\n" },
    ]);
  });
});

describe("systemd examples", () => {
  it("are named after the artifact, as a unit name", () => {
    expect(exampleAppName("Camera Uploader 2")).toBe("camera-uploader-2");
    expect(exampleAppName("  ")).toBe("my-app");
    expect(exampleAppName("meteorcli-x")).toBe("my-app");
  });

  it.each([
    ["bash", "ExecStart=bin/run.sh", "bin/run.sh"],
    ["python", "ExecStart=/usr/bin/python3 -u app/main.py", "app/main.py"],
  ] as const)(
    "%s: a unit with paths relative to the zip, and its program",
    (kind, exec, program) => {
      const entries = readZip(buildZip(systemdExample(kind, "camera")));
      expect(entries.map((entry) => entry.name)).toEqual(["camera.service", program, "README.md"]);
      expect(entries[0].text).toContain(`\n${exec}\n`);
      expect(entries[1].text).toContain("METEOR_DATA_DIR");
      expect(entries[1].mode).toBe(kind === "bash" ? 0o100755 : 0o100644);
    },
  );
});
