import { describe, expect, it } from "vitest";

import { artifactVersionsPath, suggestNextVersion } from "@/components/artifacts/artifactTypes";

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
