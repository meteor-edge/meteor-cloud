import { mkdtempSync, renameSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import { ConfigurationError } from "../src/index.js";
import { TokenSource } from "../src/token.js";

function dir() {
  return mkdtempSync(join(tmpdir(), "mc-token-"));
}

function replace(path: string, content: string) {
  writeFileSync(path + ".tmp", content);
  renameSync(path + ".tmp", path);
}

describe("token file", () => {
  it("reads the file again when it changes", () => {
    const path = join(dir(), "token");
    writeFileSync(path, "mca_one\n");
    const t = new TokenSource("", path);
    expect(t.get()).toBe("mca_one");
    replace(path, "mca_second_token");
    expect(t.get()).toBe("mca_second_token");
  });

  it("keeps the last token while the file is missing or empty", () => {
    const path = join(dir(), "token");
    writeFileSync(path, "mca_one");
    const t = new TokenSource("", path);
    expect(t.get()).toBe("mca_one");
    rmSync(path);
    expect(t.get()).toBe("mca_one");
    writeFileSync(path, "   ");
    expect(t.get()).toBe("mca_one");
  });

  it("fails without any token", () => {
    const path = join(dir(), "token");
    expect(() => new TokenSource("", path).get()).toThrow(ConfigurationError);
    writeFileSync(path, "");
    expect(() => new TokenSource("", path).get()).toThrow(/empty/);
  });

  it("refresh reports a changed token", () => {
    const path = join(dir(), "token");
    writeFileSync(path, "mca_a");
    const t = new TokenSource("", path);
    t.get();
    expect(t.refresh()).toBe(false);
    replace(path, "mca_b");
    expect(t.refresh()).toBe(true);
    expect(t.fresh(1000)).toBe(true);
    expect(new TokenSource("mca_static", "").refresh()).toBe(false);
  });
});
