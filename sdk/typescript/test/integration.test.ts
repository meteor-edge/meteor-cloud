import { afterAll, beforeAll, describe, expect, it } from "vitest";
import {
  AuthenticationError,
  CommandError,
  MeteorCloud,
  PermissionDeniedError,
  PublishError,
  silentLogger,
  ValidationError,
} from "../src/index.js";
import { Plane, skipIntegration } from "./plane.js";

describe.skipIf(skipIntegration)("against the real data plane", () => {
  let plane: Plane;
  const clients: MeteorCloud[] = [];
  const client = (token: string, retryTimeSeconds = 3) => {
    const c = new MeteorCloud({ endpoint: plane.endpoint, token, retryTimeSeconds, timeoutSeconds: 5 }, { logger: silentLogger });
    clients.push(c);
    return c;
  };

  beforeAll(async () => {
    plane = await Plane.start();
    await plane.addApp("meter", {
      publish: ["energy.**", "alerts.*"],
      read: ["energy.**", "alerts.*"],
      subscribe: ["energy.**"],
      receive_commands: true,
    });
    await plane.addApp("dashboard", { read: ["energy.**"], subscribe: ["energy.**"], send_commands: ["meter"] });
  }, 120_000);

  afterAll(async () => {
    await Promise.all(clients.map((c) => c.close()));
    await plane?.stop();
  });

  it("publishes, queries and aggregates", async () => {
    const meter = client(await plane.token("meter", "dev-1"));
    const base = Date.now() - 10 * 60_000;
    const results = await meter.telemetry.publishMany(
      "energy.house1",
      Array.from({ length: 30 }, (_, i) => ({ data: { power_w: 100 + i, heating: i % 2 === 0 }, time: new Date(base + i * 10_000), seq: i })),
    );
    expect(results.every((r) => r.ok)).toBe(true);
    const again = await meter.telemetry.publishMany("energy.house1", [{ data: { power_w: 1 }, id: results[0]!.id, time: new Date(base) }]);
    expect(again[0]!.status).toBe("duplicate");

    const dash = client(await plane.token("dashboard"));
    const page = await dash.telemetry.query("energy.house1", { limit: 10 });
    expect(page.events).toHaveLength(10);
    expect(page.events[0]).toMatchObject({ application: "meter", deviceId: "dev-1", seq: 0, data: { power_w: 100 } });
    expect(page.nextCursor).not.toBeNull();
    const all: number[] = [];
    for await (const e of dash.telemetry.queryAll("energy.house1", { pageSize: 7 })) all.push(e.seq ?? -1);
    expect(all).toEqual(Array.from({ length: 30 }, (_, i) => i));
    const heating = await dash.telemetry.query("energy.house1", { where: { heating: true }, limit: 100 });
    expect(heating.events).toHaveLength(15);
    const desc = await dash.telemetry.query("energy.house1", { order: "desc", limit: 1 });
    expect(desc.events[0]!.seq).toBe(29);

    const buckets = await dash.telemetry.aggregate("energy.house1", { field: "power_w", function: "max", bucket: "1h", start: new Date(base - 3600_000) });
    expect(buckets.reduce((n, b) => n + b.count, 0)).toBe(30);
    expect(Math.max(...buckets.map((b) => b.value ?? 0))).toBe(129);
    const counts = await dash.telemetry.aggregate("energy.house1", { function: "count", bucket: "1h", start: new Date(base - 3600_000) });
    expect(counts.reduce((n, b) => n + (b.value ?? 0), 0)).toBe(30);
  });

  it("events keep their type", async () => {
    const meter = client(await plane.token("meter"));
    await meter.events.publish("alerts.door", { open: true }, { type: "door_open" });
    const page = await meter.events.query("alerts.door");
    expect(page.events[0]).toMatchObject({ kind: "event", type: "door_open", data: { open: true } });
  });

  it("whoami shows the identity", async () => {
    const meter = client(await plane.token("meter", "dev-9"));
    const me = await meter.whoami();
    expect(me).toMatchObject({ application: "meter", deviceId: "dev-9", environment: "test" });
    expect(me.permissions.publish).toEqual(["energy.**", "alerts.*"]);
  });

  it("refuses what the application may not do", async () => {
    const dash = client(await plane.token("dashboard"));
    await expect(dash.telemetry.publish("energy.house1", { a: 1 })).rejects.toSatisfy(
      (e: unknown) => e instanceof PermissionDeniedError || e instanceof PublishError,
    );
    await expect(dash.telemetry.query("alerts.door")).rejects.toBeInstanceOf(PermissionDeniedError);
    await expect(dash.telemetry.query("energy.house1", { limit: 100000 })).rejects.toBeInstanceOf(ValidationError);
  });

  it("live subscriptions get events as they are stored", async () => {
    const dash = client(await plane.token("dashboard"));
    const sub = await dash.telemetry.subscribe("energy.*", { deviceId: "dev-live" });
    const meter = client(await plane.token("meter", "dev-live"));
    const other = client(await plane.token("meter", "dev-other"));
    await other.telemetry.publish("energy.live", { n: 0 });
    for (let n = 1; n <= 3; n++) await meter.telemetry.publish("energy.live", { n });
    const got: unknown[] = [];
    for (let i = 0; i < 3; i++) got.push((await sub.next(AbortSignal.timeout(5000))).data["n"]);
    expect(got).toEqual([1, 2, 3]);
    await expect(dash.telemetry.subscribe("alerts.door")).rejects.toBeInstanceOf(PermissionDeniedError);
    sub.close();
  });

  it("commands go from sender to handler and back", async () => {
    const meter = client(await plane.token("meter", "dev-cmd"));
    meter.commands.handle("set_setpoint", (cmd) => ({ setpoint_c: cmd.payload["setpoint_c"] }));
    meter.commands.handle("explode", () => {
      throw new Error("valve stuck");
    });
    meter.start();
    const dash = client(await plane.token("dashboard"));
    const deadline = Date.now() + 5000;
    while (!meter.connected && Date.now() < deadline) await new Promise((r) => setTimeout(r, 50));
    expect(await dash.commands.call("meter", "set_setpoint", { setpoint_c: 21 }, { deviceId: "dev-cmd", timeoutSeconds: 10 })).toEqual({
      setpoint_c: 21,
    });
    const err = await dash.commands.call("meter", "explode", {}, { timeoutSeconds: 10 }).catch((e: unknown) => e);
    expect(err).toBeInstanceOf(CommandError);
    expect(err).toMatchObject({ code: "failed" });
    expect(String((err as CommandError).message)).toContain("valve stuck");
    const sent = await dash.commands.send("meter", "set_setpoint", { setpoint_c: 19 }, { idempotencyKey: "k-1" });
    const again = await dash.commands.send("meter", "set_setpoint", { setpoint_c: 19 }, { idempotencyKey: "k-1" });
    expect(again.id).toBe(sent.id);
    expect((await dash.commands.wait(sent.id, { timeoutSeconds: 10 })).state).toBe("SUCCEEDED");
    await expect(meter.commands.send("dashboard", "x")).rejects.toBeInstanceOf(PermissionDeniedError);
  }, 30_000);

  it("a revoked token fails with AuthenticationError", async () => {
    const token = await plane.token("meter");
    const meter = client(token, 0);
    await meter.whoami();
    await plane.revoke(token);
    await expect(meter.whoami()).rejects.toBeInstanceOf(AuthenticationError);
  }, 30_000);
});
