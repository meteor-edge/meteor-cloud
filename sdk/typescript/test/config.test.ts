import { describe, expect, it } from "vitest";
import { configFromEnv, ConfigurationError, resolveConfig } from "../src/index.js";
import { localHost } from "../src/config.js";

describe("config", () => {
  it("reads the environment with defaults", () => {
    const c = configFromEnv({ METEORCLOUD_ENDPOINT: "https://data.example.com/" });
    expect(c.endpoint).toBe("https://data.example.com");
    expect(c.tokenFile).toBe("/run/secrets/meteorcloud-token");
    expect(c.timeoutSeconds).toBe(10);
    expect(c.retryTimeSeconds).toBe(30);
    expect(c.subscriptionBuffer).toBe(1000);
    expect(c.allowInsecure).toBe(false);
  });

  it("prefers an explicit token and keeps no token file then", () => {
    const c = configFromEnv({ METEORCLOUD_ENDPOINT: "https://d.example.com", METEORCLOUD_TOKEN: " mca_x " });
    expect(c.token).toBe("mca_x");
    expect(c.tokenFile).toBe("");
  });

  it("parses seconds and treats RETRY_TIME 0 as no retries", () => {
    const c = configFromEnv({
      METEORCLOUD_ENDPOINT: "https://d.example.com",
      METEORCLOUD_TIMEOUT: "2.5",
      METEORCLOUD_RETRY_TIME: "0",
    });
    expect(c.timeoutSeconds).toBe(2.5);
    expect(c.retryTimeSeconds).toBe(0);
  });

  it("refuses bad numbers", () => {
    expect(() => configFromEnv({ METEORCLOUD_ENDPOINT: "https://d.example.com", METEORCLOUD_TIMEOUT: "soon" })).toThrow(
      ConfigurationError,
    );
    expect(() => configFromEnv({ METEORCLOUD_ENDPOINT: "https://d.example.com", METEORCLOUD_RETRY_TIME: "-1" })).toThrow(
      /RETRY_TIME/,
    );
  });

  it("refuses a missing or malformed endpoint", () => {
    expect(() => configFromEnv({})).toThrow(expect.objectContaining({ code: "no_endpoint" }));
    expect(() => configFromEnv({ METEORCLOUD_ENDPOINT: "data.example.com" })).toThrow(
      expect.objectContaining({ code: "bad_endpoint" }),
    );
  });

  it("refuses http to a public address unless allowed", () => {
    expect(() => configFromEnv({ METEORCLOUD_ENDPOINT: "http://data.example.com" })).toThrow(
      expect.objectContaining({ code: "insecure_endpoint" }),
    );
    const c = configFromEnv({ METEORCLOUD_ENDPOINT: "http://data.example.com", METEORCLOUD_ALLOW_INSECURE: "yes" });
    expect(c.allowInsecure).toBe(true);
    for (const ok of ["http://localhost:8081", "http://10.1.2.3", "http://192.168.0.9:80", "http://[::1]:8081", "http://dataplane:8081"]) {
      expect(configFromEnv({ METEORCLOUD_ENDPOINT: ok }).endpoint).toBe(ok);
    }
  });

  it("knows which hosts are local", () => {
    for (const h of ["localhost", "a.localhost", "127.0.0.1", "10.0.0.1", "172.16.5.4", "172.31.0.1", "192.168.1.1", "169.254.1.1", "::1", "fd00::1", "fe80::1", "box"]) {
      expect(localHost(h), h).toBe(true);
    }
    for (const h of ["8.8.8.8", "172.32.0.1", "example.com", "2001:db8::1", "::ffff:8.8.8.8"]) {
      expect(localHost(h), h).toBe(false);
    }
  });

  it("overrides win over the environment", () => {
    const c = configFromEnv({ METEORCLOUD_ENDPOINT: "https://a.example.com", METEORCLOUD_TOKEN: "env" }, {
      endpoint: "https://b.example.com",
      token: "mine",
    });
    expect(c.endpoint).toBe("https://b.example.com");
    expect(c.token).toBe("mine");
  });

  it("needs a token or token file", () => {
    expect(() => resolveConfig({ endpoint: "https://a.example.com" })).toThrow(
      expect.objectContaining({ code: "no_credentials" }),
    );
  });
});
