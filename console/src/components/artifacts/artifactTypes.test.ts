import { describe, expect, it } from "vitest";

import {
  artifactVersionsPath,
  hasVersionNumber,
  nextFreeVersion,
  specText,
  suggestNextVersion,
  versionTaken,
} from "@/components/artifacts/artifactTypes";

describe("suggestNextVersion", () => {
  it.each([
    ["1.4.0", "1.4.1"],
    ["1.4", "1.5"],
    ["v3", "v4"],
    ["2026.01.09", "2026.01.10"],
    ["1.0.0-rc1", "1.0.0-rc2"],
    ["1.9.9", "1.9.10"],
    ["2.0.0-beta", "2.0.1-beta"],
  ])("%s → %s", (version, next) => {
    expect(suggestNextVersion(version)).toBe(next);
  });

  it("has no suggestion without a number", () => {
    expect(suggestNextVersion("latest")).toBe("");
    expect(suggestNextVersion(undefined)).toBe("");
  });
});

describe("artifactVersionsPath", () => {
  it("encodes the name and optional version", () => {
    expect(artifactVersionsPath("org-1", { kind: "docker", name: "web app" })).toBe(
      "/organizations/org-1/artifacts/docker/web%20app",
    );
    expect(artifactVersionsPath("org-1", { kind: "docker", name: "web", version: "1.0+b" })).toBe(
      "/organizations/org-1/artifacts/docker/web?version=1.0%2Bb",
    );
  });
});

describe("next free version", () => {
  it("counts up from the highest numbered version and skips taken ones", () => {
    expect(nextFreeVersion(["latest", "1.0.2", "1.0.10", "1.0.9"])).toBe("1.0.11");
    expect(nextFreeVersion(["2", "latest", "3"])).toBe("4");
    expect(nextFreeVersion(["latest"])).toBe("1");
    expect(nextFreeVersion([])).toBe("1");
    expect(nextFreeVersion(["latest", "1", "2"])).toBe("3");
    expect(nextFreeVersion(["v1", "V2"])).toBe("V3");
  });

  it("tells taken versions and ones with no number", () => {
    expect(versionTaken(" 1.0.3 ", ["1.0.3"])).toBe(true);
    expect(versionTaken("V2", ["v2"])).toBe(true);
    expect(versionTaken("3", ["2"])).toBe(false);
    expect(hasVersionNumber("latest")).toBe(false);
    expect(hasVersionNumber("v2")).toBe(true);
  });
});

describe("specText", () => {
  it("leaves a bundle's files out of the editable settings", () => {
    const spec = { unit_name: "camera.service", start: true, files: [{ path: "bin/run.sh" }] };
    expect(JSON.parse(specText(spec))).toEqual({ unit_name: "camera.service", start: true });
    expect(specText(null)).toBe("");
  });
});
