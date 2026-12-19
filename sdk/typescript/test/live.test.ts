import { mkdtempSync, renameSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterEach, describe, expect, it } from "vitest";
import {
  AuthenticationError,
  ClosedError,
  CommandError,
  CommandTimeoutError,
  MeteorCloud,
  PermissionDeniedError,
  silentLogger,
  type ConfigOptions,
} from "../src/index.js";
import { fakeServer, json } from "./fake.js";
import { commandFrame, event, wsFake } from "./wsfake.js";

const clients: MeteorCloud[] = [];
afterEach(async () => {
  await Promise.all(clients.splice(0).map((c) => c.close()));
});

function client(url: string, extra: ConfigOptions = {}): MeteorCloud {
  const c = new MeteorCloud(
    { endpoint: url, token: "mca_ws", retryTimeSeconds: 3, timeoutSeconds: 3, reconnectMaxDelaySeconds: 1, ...extra },
    { logger: silentLogger },
  );
  clients.push(c);
  return c;
}

const wait = (ms: number) => new Promise((r) => setTimeout(r, ms));

describe("live subscriptions", () => {
  it("receives events and subscribes again after a reconnect", async () => {
    const f = await wsFake(async (c, n) => {
      const sub = await c.await("subscribe");
      c.send({ type: "subscribed", id: sub["id"] });
      c.send(event(sub["id"], n));
      if (n === 1) c.close(1011, "restart");
    });
    const cl = client(f.url);
    const sub = await cl.telemetry.subscribe("energy.*", { deviceId: "dev-1" });
    expect((await sub.next()).data).toEqual({ i: 1 });
    expect((await sub.next()).data).toEqual({ i: 2 });
    expect(f.conns).toHaveLength(2);
    const [first] = f.conns[0]!.frames;
    expect(first).toMatchObject({ op: "subscribe", stream: "energy.*", kind: "telemetry", device_id: "dev-1" });
    expect(f.conns[1]!.frames[0]!["id"]).toBe(first!["id"]);
    expect(cl.connected).toBe(true);
    sub.close();
    await f.conns[1]!.await("unsubscribe");
  });

  it("a refused subscription throws PermissionDeniedError", async () => {
    const f = await wsFake(async (c) => {
      const sub = await c.await("subscribe");
      c.send({ type: "error", id: sub["id"], code: "forbidden_stream", message: "not allowed" });
    });
    await expect(client(f.url).telemetry.subscribe("billing.secret")).rejects.toBeInstanceOf(PermissionDeniedError);
  });

  it("a refusal after a reconnect ends the subscription with the error", async () => {
    const f = await wsFake(async (c, n) => {
      const sub = await c.await("subscribe");
      if (n === 1) {
        c.send({ type: "subscribed", id: sub["id"] });
        c.close(1011);
      } else {
        c.send({ type: "error", id: sub["id"], code: "forbidden_stream", message: "permission removed" });
      }
    });
    const sub = await client(f.url).telemetry.subscribe("energy.x");
    await expect(sub.next()).rejects.toBeInstanceOf(PermissionDeniedError);
    expect(sub.closed).toBe(true);
    expect(sub.error?.code).toBe("forbidden_stream");
  });

  it("a full buffer applies backpressure and drops nothing", async () => {
    const f = await wsFake(async (c) => {
      const sub = await c.await("subscribe");
      c.send({ type: "subscribed", id: sub["id"] });
      for (let i = 0; i < 50; i++) c.send(event(sub["id"], i));
    });
    const sub = await client(f.url, { subscriptionBuffer: 2 }).telemetry.subscribe("energy.x");
    await wait(200); // the buffer fills, the reader is slow
    const got: number[] = [];
    for await (const ev of sub) {
      got.push(ev.data["i"] as number);
      if (got.length === 50) break;
    }
    expect(got).toEqual(Array.from({ length: 50 }, (_, i) => i));
    expect(sub.closed).toBe(true); // break closes it
  });

  it("reads the token file again after close 4401", async () => {
    const dir = mkdtempSync(join(tmpdir(), "mc-ws-"));
    const path = join(dir, "token");
    writeFileSync(path, "mca_old");
    const f = await wsFake(async (c, n) => {
      const sub = await c.await("subscribe");
      c.send({ type: "subscribed", id: sub["id"] });
      if (n === 1) {
        writeFileSync(path + ".tmp", "mca_new");
        renameSync(path + ".tmp", path);
        c.close(4401, "revoked");
      } else {
        c.send(event(sub["id"], 7));
      }
    });
    const sub = await client(f.url, { token: undefined, tokenFile: path }).telemetry.subscribe("energy.x");
    expect((await sub.next()).data).toEqual({ i: 7 });
    expect(f.tokens).toEqual(["Bearer mca_old", "Bearer mca_new"]);
  });

  it("a refused upgrade fails a waiting subscribe at once", async () => {
    const f = await wsFake(() => {});
    for (let i = 1; i <= 5; i++) f.refuse.set(i, 401);
    const start = Date.now();
    await expect(client(f.url, { timeoutSeconds: 4 }).telemetry.subscribe("energy.x")).rejects.toBeInstanceOf(AuthenticationError);
    expect(Date.now() - start).toBeLessThan(2000);
  });

  it("returns an unconfirmed subscription after the timeout, which becomes active later", async () => {
    const f = await wsFake(async (c, n) => {
      const sub = await c.await("subscribe");
      if (n === 1) return; // never answers
      c.send({ type: "subscribed", id: sub["id"] });
      c.send(event(sub["id"], 3));
    });
    const cl = client(f.url, { timeoutSeconds: 0.5 });
    const sub = await cl.telemetry.subscribe("energy.x");
    f.conns[0]!.close(1011);
    expect((await sub.next()).data).toEqual({ i: 3 });
  });

  it("next takes a signal; close ends readers", async () => {
    const f = await wsFake(async (c) => {
      const sub = await c.await("subscribe");
      c.send({ type: "subscribed", id: sub["id"] });
    });
    const sub = await client(f.url).telemetry.subscribe("energy.x");
    await expect(sub.next(AbortSignal.timeout(100))).rejects.toMatchObject({ name: "TimeoutError" });
    const pending = sub.next();
    sub.close();
    await expect(pending).rejects.toBeInstanceOf(ClosedError);
    await sub.done();
  });

  it("handles a large event split over several reads", async () => {
    const big = "x".repeat(200_000);
    const f = await wsFake(async (c) => {
      const sub = await c.await("subscribe");
      c.send({ type: "subscribed", id: sub["id"] });
      c.send({ type: "event", subscription: sub["id"], event: { id: "big", stream: "s", kind: "telemetry", time: "2026-12-19T10:00:00Z", data: { big } } });
    });
    const sub = await client(f.url).telemetry.subscribe("energy.x");
    expect((await sub.next()).data["big"]).toBe(big);
  });
});

describe("command handlers", () => {
  it("run once, acknowledge in order, and report failures", async () => {
    const f = await wsFake(async (c) => {
      c.send(commandFrame("c1", "set_mode", { mode: "eco" }));
      c.send(commandFrame("c2", "reboot"));
      c.send(commandFrame("c3", "broken"));
      c.send(commandFrame("c4", "count"));
      await wait(300);
      c.send(commandFrame("c1", "set_mode", { mode: "eco" })); // delivered again after it finished
    });
    const cl = client(f.url);
    let calls = 0;
    cl.commands.handle("set_mode", (cmd) => {
      calls++;
      return { mode: cmd.payload["mode"] };
    });
    cl.commands.handle("broken", () => {
      throw new Error("valve stuck");
    });
    cl.commands.handle("count", async () => 42);
    cl.start();
    await wait(800);
    expect(calls).toBe(1);
    const by = (id: string) => f.acks.filter((a) => a["id"] === id);
    expect(by("c1").map((a) => a["status"])).toEqual(["received", "executing", "succeeded", "succeeded"]);
    expect(by("c1")[2]!["result"]).toEqual({ mode: "eco" });
    expect(by("c2").map((a) => a["status"])).toEqual(["received", "failed"]);
    expect(String(by("c2")[1]!["error"])).toContain("reboot");
    expect(by("c3").at(-1)).toMatchObject({ status: "failed" });
    expect(String(by("c3").at(-1)!["error"])).toContain("valve stuck");
    expect(by("c4").at(-1)).toMatchObject({ status: "succeeded", result: { value: 42 } });
  });

  it("a refused receipt does not run the handler", async () => {
    const f = await wsFake((c) => c.send(commandFrame("c1", "x")));
    f.ackStatus = 403;
    const cl = client(f.url);
    let ran = false;
    cl.commands.handle("*", () => {
      ran = true;
    });
    cl.start();
    await wait(400);
    expect(ran).toBe(false);
  });

  it("a command that already ended does not run", async () => {
    const f = await wsFake((c) => c.send(commandFrame("c1", "x")));
    f.ackState = "TIMEOUT";
    const cl = client(f.url);
    let ran = false;
    cl.commands.handle("*", () => {
      ran = true;
    });
    cl.start();
    await wait(400);
    expect(ran).toBe(false);
    expect(f.acks.map((a) => a["status"])).toEqual(["received"]);
  });

  it("commands reach handlers when subscribe opened the connection", async () => {
    const f = await wsFake(async (c) => {
      const sub = await c.await("subscribe");
      c.send({ type: "subscribed", id: sub["id"] });
      c.send(commandFrame("c1", "x"));
    });
    const cl = client(f.url);
    const ran = new Promise<void>((r) => cl.commands.handle("x", () => r()));
    await cl.telemetry.subscribe("energy.x");
    await ran;
  });

  it("without handlers commands are left unacknowledged", async () => {
    const f = await wsFake(async (c) => {
      const sub = await c.await("subscribe");
      c.send({ type: "subscribed", id: sub["id"] });
      c.send(commandFrame("c1", "x"));
    });
    await client(f.url).telemetry.subscribe("energy.x");
    await wait(300);
    expect(f.acks).toEqual([]);
  });

  it("close lets running handlers finish and use the client", async () => {
    const f = await wsFake((c) => c.send(commandFrame("c1", "slow")));
    const cl = client(f.url);
    let callError: unknown;
    const started = new Promise<void>((r) =>
      cl.commands.handle("slow", async () => {
        r();
        await wait(200); // close is draining by now
        callError = await cl.whoami().catch((e: unknown) => e);
        return { done: true };
      }),
    );
    const ac = new AbortController();
    void started.then(() => ac.abort());
    await cl.run({ signal: ac.signal, handleSignals: false });
    expect(callError).not.toBeInstanceOf(ClosedError);
    expect(f.acks.at(-1)).toMatchObject({ id: "c1", status: "succeeded", result: { done: true } });
    await expect(cl.whoami()).rejects.toBeInstanceOf(ClosedError);
    await expect(cl.telemetry.subscribe("x")).rejects.toBeInstanceOf(ClosedError);
  });
});

describe("sending commands", () => {
  const cmd = (state: string, extra: Record<string, unknown> = {}) => ({ id: "cmd-1", name: "set", state, payload: {}, ...extra });

  it("send, wait and call", async () => {
    let gets = 0;
    const f = await fakeServer((req, _n, res) => {
      if (req.method === "POST") return json(res, 202, cmd("PENDING", { idempotency_key: req.body.idempotency_key }));
      gets++;
      json(res, 200, gets < 3 ? cmd("EXECUTING") : cmd("SUCCEEDED", { result: { ok: true } }));
    });
    const cl = client(f.url);
    const sent = await cl.commands.send("thermostat", "set", { c: 21 }, { deviceId: "dev-1", timeoutSeconds: 30, maxAttempts: 2 });
    expect(sent.state).toBe("PENDING");
    expect(f.seen[0]!.body).toMatchObject({
      application: "thermostat",
      name: "set",
      payload: { c: 21 },
      device_id: "dev-1",
      timeout_seconds: 30,
      max_attempts: 2,
    });
    expect(f.seen[0]!.body.idempotency_key).toMatch(/^[0-9a-f]{32}$/);
    const done = await cl.commands.wait("cmd-1");
    expect(done.result).toEqual({ ok: true });
    gets = 0;
    expect(await cl.commands.call("thermostat", "set", {})).toEqual({ ok: true });
  });

  it("call throws CommandError with the final state", async () => {
    const f = await fakeServer((req, _n, res) => {
      if (req.method === "POST") return json(res, 202, cmd("PENDING"));
      json(res, 200, cmd("FAILED", { error: "valve stuck" }));
    });
    const err = await client(f.url).commands.call("t", "set").catch((e: unknown) => e);
    expect(err).toBeInstanceOf(CommandError);
    expect(err).toMatchObject({ code: "failed", message: "valve stuck" });
    expect((err as CommandError).command?.state).toBe("FAILED");
  });

  it("wait with a time limit throws CommandTimeoutError", async () => {
    const f = await fakeServer((_req, _n, res) => json(res, 200, cmd("EXECUTING")));
    const err = await client(f.url).commands.wait("cmd-1", { timeoutSeconds: 0.5 }).catch((e: unknown) => e);
    expect(err).toBeInstanceOf(CommandTimeoutError);
    expect(err).toBeInstanceOf(CommandError);
    expect((err as CommandTimeoutError).command?.state).toBe("EXECUTING");
  });
});
