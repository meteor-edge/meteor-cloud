import { describe, expect, it } from "vitest";

import {
  bundleChoices,
  bundlePathProblem,
  checkBundle,
  filesPayload,
  textToBase64,
  type BundleFile,
} from "@/lib/stackFiles";
import { nextStackVersion } from "@/lib/stackUpdates";

const file = (path: string, extra: Partial<BundleFile> = {}): BundleFile => ({
  path,
  size_bytes: 1,
  text: "x",
  ...extra,
});

describe("stack files", () => {
  it("checks paths like the server", () => {
    expect(bundlePathProblem("nginx/nginx.conf")).toBeNull();
    expect(bundlePathProblem("../etc/passwd")).toMatch(/no empty, \. or \.\. parts/);
    expect(bundlePathProblem("/etc/passwd")).toMatch(/relative/);
    expect(bundlePathProblem("a\\b")).toMatch(/relative/);
    expect(bundlePathProblem("compose.yaml")).toMatch(/Compose file/);
  });

  it("offers files and the folders that hold them", () => {
    expect(bundleChoices([file("html/css/a.css"), file("nginx.conf")])).toEqual([
      { path: "html", folder: true },
      { path: "html/css", folder: true },
      { path: "html/css/a.css", folder: false },
      { path: "nginx.conf", folder: false },
    ]);
  });

  it("errors on mounts without files and warns about unused files and host paths", () => {
    const check = checkBundle(
      [
        {
          name: "web",
          image: "nginx",
          files: ["./html/:/usr/share/nginx/html", "./missing.conf:/etc/x.conf"],
          binds: ["/opt/logs:/logs"],
        },
      ],
      [file("html/index.html"), file("notes.txt")],
    );
    expect(check.errors).toEqual([
      "web: ./missing.conf is not in the stack's files. Add it to the zip at that path, next to compose.yaml.",
    ]);
    expect(check.warnings.join("\n")).toMatch(/notes\.txt is not mounted/);
    expect(check.warnings.join("\n")).toMatch(/\/opt\/logs is a path on the device/);
    expect(check.warnings.join("\n")).not.toMatch(/index\.html/);
  });

  it("sends kept files by path and the rest with their content", () => {
    const files = [
      file("a.txt", { keep: true }),
      file("b.txt", { text: "héllo" }),
      file("c.bin", { text: null, content_base64: "AAE=" }),
    ];
    expect(filesPayload(files, "v1")).toEqual({
      files_from: "v1",
      files: [
        { path: "a.txt", keep: true },
        { path: "b.txt", content_base64: textToBase64("héllo") },
        { path: "c.bin", content_base64: "AAE=" },
      ],
    });
    expect(atob(textToBase64("héllo"))).toBe(
      String.fromCharCode(...new TextEncoder().encode("héllo")),
    );
    // Without a version to copy from, a kept text file is sent again.
    expect(filesPayload([file("a.txt", { keep: true })], null)).toEqual({
      files: [{ path: "a.txt", content_base64: textToBase64("x") }],
    });
    expect(filesPayload([], "v1")).toEqual({});
  });

  it("keeps a stack's files when an image update saves the next version", () => {
    const payload = nextStackVersion(
      {
        id: "v3",
        name: "web",
        spec: { services: [{ name: "web", image: "nginx:1.27" }], files: [{ path: "nginx.conf" }] },
      } as never,
      [],
    );
    expect(payload.files).toEqual([{ path: "nginx.conf", keep: true }]);
    expect(payload.files_from).toBe("v3");
  });
});
