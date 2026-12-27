import { describe, expect, it } from "vitest";

import {
  manifestImages,
  manifestValue,
  nextVersion,
  setManifestImage,
  setManifestValue,
  sortedPaths,
} from "@/components/hub/appFiles";

const TOML = `schema = 1
title = "Shop \\"floor\\""
version = "2.5.13-1"

[[form]]
title = "not the app's"

[[stack.services]]
image = "one:1"
image_digest = "sha256:aa"
[[stack.services]]
image = "two:2"
`;

describe("app.toml quick fields", () => {
  it("reads and writes the app's own values and leaves the rest alone", () => {
    expect(manifestValue(TOML, "title")).toBe('Shop "floor"');
    expect(manifestValue(TOML, "summary")).toBeNull();
    expect(manifestValue('summary = """\nlong"""\n', "summary")).toBeNull();
    const changed = setManifestValue(TOML, "title", 'A "new" $& name');
    expect(manifestValue(changed, "title")).toBe('A "new" $& name');
    expect(changed.replace('A \\"new\\" $& name', 'Shop \\"floor\\"')).toBe(TOML);
  });

  it("changes one service's image", () => {
    expect(manifestImages(TOML)).toEqual(["one:1", "two:2"]);
    const changed = setManifestImage(TOML, 1, "two:3");
    expect(manifestImages(changed)).toEqual(["one:1", "two:3"]);
    expect(changed).toContain('image_digest = "sha256:aa"');
    expect(manifestImages('image = """web:1"""\n')).toEqual([]);
  });

  it("counts the packaging revision up", () => {
    expect(nextVersion("2026.12.3-9")).toBe("2026.12.3-10");
    expect(nextVersion("1.0")).toBe("1.0-1");
    expect(nextVersion("1.0-9007199254740992")).toBe("1.0-9007199254740993");
    expect(nextVersion("2026.12.3-4", true)).toBe("2026.12.3-4-1");
    expect(nextVersion("2026.12.3-4-1")).toBe("2026.12.3-4-2");
  });

  it("lists app.toml first and the app's own files last", () => {
    const files = ["files/a.sh", "README.md", "icon.svg", "app.toml"].map((path) => ({ path }));
    expect(sortedPaths(files)).toEqual(["app.toml", "icon.svg", "README.md", "files/a.sh"]);
  });
});
