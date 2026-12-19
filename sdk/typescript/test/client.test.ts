import { mkdtempSync, renameSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterEach, describe, expect, it } from "vitest";
import {
  AuthenticationError,
  ClosedError,
  MeteorCloud,
  NotFoundError,
  PermissionDeniedError,
  PublishError,
  RateLimitedError,
  silentLogger,
  UnavailableError,
  ValidationError,
  type ConfigOptions,
} from "../src/index.js";
import { errBody, fakeServer, json, storeAll } from "./fake.js";

const UUID7 = /^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;
const clients: MeteorCloud[] = [];
afterEach(async () => {
  await Promise.all(clients.splice(0).map((c) => c.close()));
});

function client(url: string, extra: ConfigOptions = {}): { c: MeteorCloud; delays: number[] } {
  const c = new MeteorCloud({ endpoint: url, token: "mca_test", retryTimeSeconds: 20, timeoutSeconds: 2, ...extra }, {
    logger: silentLogger,
  });
  const delays: number[] = [];
  let offset = 0;
  c.http.now = () => Date.now() + offset;
  c.http.sleep = async (ms) => {
    delays.push(ms);
    offset += ms;
  };
  clients.push(c);
  return { c, delays };
}

describe("publish", () => {
  it("sends the token, a UUIDv7 id and the kind", async () => {
    const f = await fakeServer((req, _n, res) => storeAll(req, res));
    const { c } = client(f.url);
    const r = await c.telemetry.publish("energy.meter", { power_w: 230 }, { seq: 4, time: new Date("2026-12-19T10:00:00Z") });
    expect(r.ok).toBe(true);
    expect(r.status).toBe("stored");
    expect(r.id).toMatch(UUID7);
    const req = f.seen[0]!;
    expect(req.headers.authorization).toBe("Bearer mca_test");
    expect(req.headers["user-agent"]).toMatch(/^meteorcloud-typescript\/\d/);
    expect(req.body.messages[0]).toMatchObject({
      kind: "telemetry",
      stream: "energy.meter",
      data: { power_w: 230 },
      seq: 4,
      time: "2026-12-19T10:00:00.000Z",
    });
  });

  it("keeps the same id across retries and honours Retry-After", async () => {
    const f = await fakeServer((req, n, res) => {
      if (n === 0) return json(res, 503, errBody("overloaded"), { "Retry-After": "3" });
      if (n === 1) return json(res, 429, errBody("rate_limited"));
      storeAll(req, res);
    });
    const { c, delays } = client(f.url);
    const r = await c.events.publish("alerts.door", { open: true }, { type: "door_open" });
    expect(f.seen).toHaveLength(3);
    expect(new Set(f.seen.map((s) => s.body.messages[0].id))).toEqual(new Set([r.id]));
    expect(delays[0]).toBeGreaterThanOrEqual(3000);
    expect(f.seen[0]!.body.messages[0].type).toBe("door_open");
  });

  it("caps Retry-After at 30 s and stops at the retry time", async () => {
    const f = await fakeServer((_req, _n, res) => json(res, 503, errBody("overloaded"), { "Retry-After": "120" }));
    const { c, delays } = client(f.url, { retryTimeSeconds: 40 });
    await expect(c.telemetry.publish("s", { a: 1 })).rejects.toBeInstanceOf(UnavailableError);
    expect(delays).toEqual([30000]); // a second 30 s wait would pass the 40 s budget
    expect(f.seen).toHaveLength(2);
  });

  it("does not retry with retry time 0", async () => {
    const f = await fakeServer((_req, _n, res) => json(res, 503, errBody("overloaded")));
    const { c } = client(f.url, { retryTimeSeconds: 0 });
    await expect(c.telemetry.publish("s", { a: 1 })).rejects.toMatchObject({ code: "overloaded", status: 503 });
    expect(f.seen).toHaveLength(1);
  });

  it("retries network errors", async () => {
    const f = await fakeServer((req, n, res) => {
      if (n === 0) return res.socket?.destroy();
      storeAll(req, res);
    });
    const { c } = client(f.url);
    await c.telemetry.publish("s", { a: 1 });
    expect(f.seen).toHaveLength(2);
  });

  it("gives up on an attempt that takes longer than the timeout", async () => {
    const f = await fakeServer((req, n, res) => {
      if (n === 0) return; // never answers
      storeAll(req, res);
    });
    const { c } = client(f.url, { timeoutSeconds: 0.2 });
    const start = Date.now();
    await c.telemetry.publish("s", { a: 1 });
    expect(Date.now() - start).toBeLessThan(2000);
    expect(f.seen).toHaveLength(2);
  });

  it("throws PublishError for a rejected message", async () => {
    const f = await fakeServer((req, _n, res) =>
      json(res, 200, { results: [{ id: req.body.messages[0].id, status: "rejected", error: { code: "too_old", message: "old" } }] }),
    );
    const { c } = client(f.url);
    await expect(c.telemetry.publish("s", { a: 1 })).rejects.toMatchObject({ code: "too_old", name: "PublishError" });
    await expect(c.telemetry.publish("s", { a: 1 })).rejects.toBeInstanceOf(PublishError);
  });

  it("refuses data that is not a JSON object", async () => {
    const f = await fakeServer((req, _n, res) => storeAll(req, res));
    const { c } = client(f.url);
    for (const bad of [null, [1], "x", 3, { v: Number.NaN }, { v: Infinity }, { v: 1n }]) {
      await expect(c.telemetry.publish("s", bad as never)).rejects.toBeInstanceOf(ValidationError);
    }
    expect(f.seen).toHaveLength(0);
  });

  it("publishMany splits into requests of 500 and keeps order", async () => {
    const f = await fakeServer((req, _n, res) =>
      json(res, 200, {
        results: req.body.messages.map((m: any) => (m.data.i === 7 ? { id: m.id, status: "rejected", error: { code: "x" } } : { id: m.id, status: "stored" })),
      }),
    );
    const { c } = client(f.url);
    const results = await c.telemetry.publishMany(
      "s",
      Array.from({ length: 1200 }, (_, i) => ({ data: { i } })),
    );
    expect(f.seen.map((s) => s.body.messages.length)).toEqual([500, 500, 200]);
    expect(results).toHaveLength(1200);
    expect(results[7]).toMatchObject({ ok: false, errorCode: "x" });
    expect(results.filter((r) => r.ok)).toHaveLength(1199);
    expect(f.seen[0]!.body.messages[3].data).toEqual({ i: 3 });
  });

  it("publishMany names the bad message", async () => {
    const { c } = client("http://127.0.0.1:1");
    await expect(c.telemetry.publishMany("s", [{ data: { a: 1 } }, { data: [] as never }])).rejects.toThrow(/message 1/);
  });

  it("a result list of the wrong length is an error", async () => {
    const f = await fakeServer((_req, _n, res) => json(res, 200, { results: [] }));
    const { c } = client(f.url);
    await expect(c.telemetry.publish("s", { a: 1 })).rejects.toMatchObject({ code: "bad_response" });
  });
});

describe("errors", () => {
  it("maps statuses to classes", async () => {
    const cases: Array<[number, new (...a: never[]) => Error]> = [
      [403, PermissionDeniedError],
      [404, NotFoundError],
      [400, ValidationError],
      [422, ValidationError],
    ];
    for (const [status, type] of cases) {
      const f = await fakeServer((_req, _n, res) => json(res, status, errBody("e" + status, "why")));
      const { c } = client(f.url);
      const err = await c.whoami().catch((e: unknown) => e);
      expect(err, String(status)).toBeInstanceOf(type);
      expect(err).toMatchObject({ code: "e" + status, status, message: "why" });
    }
  });

  it("429 that never ends is RateLimitedError", async () => {
    const f = await fakeServer((_req, _n, res) => json(res, 429, errBody("rate_limited")));
    const { c } = client(f.url, { retryTimeSeconds: 0 });
    await expect(c.whoami()).rejects.toBeInstanceOf(RateLimitedError);
  });

  it("an answer that is not JSON is not retried", async () => {
    const f = await fakeServer((_req, _n, res) => {
      res.writeHead(200);
      res.end("<html>");
    });
    const { c } = client(f.url);
    await expect(c.whoami()).rejects.toMatchObject({ code: "bad_response" });
    expect(f.seen).toHaveLength(1);
  });

  it("401 with a token file that changed is retried with the new token", async () => {
    const dir = mkdtempSync(join(tmpdir(), "mc-401-"));
    const path = join(dir, "token");
    writeFileSync(path, "mca_old");
    const f = await fakeServer((req, _n, res) => {
      if (req.headers.authorization === "Bearer mca_old") {
        writeFileSync(path + ".tmp", "mca_new");
        renameSync(path + ".tmp", path);
        return json(res, 401, errBody("invalid_token"));
      }
      json(res, 200, { organization_id: "o", application: "a", permissions: {} });
    });
    const { c } = client(f.url, { token: undefined, tokenFile: path });
    const me = await c.whoami();
    expect(me.application).toBe("a");
    expect(f.seen.map((s) => s.headers.authorization)).toEqual(["Bearer mca_old", "Bearer mca_new"]);
  });

  it("401 for a token that is not new fails without retrying for long", async () => {
    const f = await fakeServer((_req, _n, res) => json(res, 401, errBody("invalid_token")));
    const { c, delays } = client(f.url);
    await expect(c.whoami()).rejects.toBeInstanceOf(AuthenticationError);
    // The static token counts as just loaded, so it gets the 15 s grace, then fails.
    expect(delays.every((d) => d >= 1000)).toBe(true);
    expect(delays.slice(0, -1).reduce((a, b) => a + b, 0)).toBeLessThan(15000);
  });

  it("an aborted call rejects with the abort reason", async () => {
    const f = await fakeServer(() => {});
    const { c } = client(f.url);
    const ac = new AbortController();
    const p = c.whoami({ signal: ac.signal });
    setTimeout(() => ac.abort(new Error("stop")), 50);
    await expect(p).rejects.toThrow("stop");
  });

  it("calls after close throw ClosedError", async () => {
    const { c } = client("http://127.0.0.1:1");
    await c.close();
    await expect(c.telemetry.publish("s", { a: 1 })).rejects.toBeInstanceOf(ClosedError);
    await expect(c.whoami()).rejects.toBeInstanceOf(ClosedError);
  });
});

describe("query and aggregate", () => {
  const ev = (i: number) => ({
    id: "e" + i,
    kind: "telemetry",
    stream: "s",
    organization_id: "o",
    application: "a",
    device_id: "d1",
    time: "2026-12-19T10:00:00Z",
    seq: i,
    data: { i },
  });

  it("sends filters and maps events", async () => {
    const f = await fakeServer((_req, _n, res) => json(res, 200, { events: [ev(1)], next_cursor: "c2" }));
    const { c } = client(f.url);
    const page = await c.telemetry.query("energy.meter", {
      start: new Date("2026-12-19T09:00:00Z"),
      limit: 10,
      order: "desc",
      deviceId: "d1",
      where: { heating: true },
    });
    const q = f.seen[0]!.query;
    expect(f.seen[0]!.path).toBe("/v1/streams/energy.meter/data");
    expect(Object.fromEntries(q)).toEqual({
      kind: "telemetry",
      start: "2026-12-19T09:00:00.000Z",
      device_id: "d1",
      filter: '{"heating":true}',
      limit: "10",
      order: "desc",
    });
    expect(page.nextCursor).toBe("c2");
    expect(page.events[0]).toMatchObject({ id: "e1", deviceId: "d1", seq: 1, data: { i: 1 }, environment: null });
    expect(page.events[0]!.time.toISOString()).toBe("2026-12-19T10:00:00.000Z");
  });

  it("queryAll follows cursors and stops at maxEvents", async () => {
    const f = await fakeServer((req, _n, res) => {
      const cursor = req.query.get("cursor");
      if (!cursor) return json(res, 200, { events: [ev(1), ev(2)], next_cursor: "p2" });
      if (cursor === "p2") return json(res, 200, { events: [ev(3), ev(4)], next_cursor: "p3" });
      json(res, 200, { events: [ev(5)], next_cursor: null });
    });
    const { c } = client(f.url);
    const all: string[] = [];
    for await (const e of c.telemetry.queryAll("s", { pageSize: 2 })) all.push(e.id);
    expect(all).toEqual(["e1", "e2", "e3", "e4", "e5"]);
    expect(f.seen[0]!.query.get("limit")).toBe("2");
    const some: string[] = [];
    for await (const e of c.telemetry.queryAll("s", { maxEvents: 3 })) some.push(e.id);
    expect(some).toEqual(["e1", "e2", "e3"]);
  });

  it("aggregate sends function, bucket and field", async () => {
    const f = await fakeServer((_req, _n, res) =>
      json(res, 200, { buckets: [{ start: "2026-12-19T10:00:00Z", value: 21.5, count: 3 }, { start: "2026-12-19T10:05:00Z", value: null, count: 0 }] }),
    );
    const { c } = client(f.url);
    const b = await c.inference.aggregate("s", { field: "t", function: "max", bucket: "5m" });
    expect(Object.fromEntries(f.seen[0]!.query)).toMatchObject({ kind: "inference", aggregate: "max", bucket: "5m", field: "t" });
    expect(b).toEqual([
      { start: new Date("2026-12-19T10:00:00Z"), value: 21.5, count: 3 },
      { start: new Date("2026-12-19T10:05:00Z"), value: null, count: 0 },
    ]);
  });

  it("whoami maps the identity", async () => {
    const f = await fakeServer((_req, _n, res) =>
      json(res, 200, {
        organization_id: "o",
        application_id: "ai",
        application: "meter",
        environment: "prod",
        device_id: null,
        credential_id: "cr",
        expires_at: "2027-01-01T00:00:00Z",
        permissions: { publish: ["energy.*"], subscribe: [], read: ["**"], receive_commands: true, send_commands: [] },
      }),
    );
    const { c } = client(f.url);
    expect(await c.whoami()).toMatchObject({
      application: "meter",
      deviceId: null,
      environment: "prod",
      permissions: { publish: ["energy.*"], read: ["**"], receiveCommands: true },
    });
  });
});
