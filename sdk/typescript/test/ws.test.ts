import { mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import { ConfigurationError, MeteorCloud, silentLogger } from "../src/index.js";
import { dial, HandshakeError } from "../src/ws.js";
import { wsFake } from "./wsfake.js";

const wait = (ms: number) => new Promise((r) => setTimeout(r, ms));

describe("websocket client", () => {
  it("keeps a connection paused for backpressure open and delivers everything in order", async () => {
    const f = await wsFake(async (c) => {
      for (let i = 0; i < 40; i++) c.send({ i });
    });
    const ws = await dial(f.url.replace("http", "ws") + "/v1/stream", { headers: {}, timeoutMs: 2000, maxMessageBytes: 1 << 20, pingMs: 100 });
    const got: number[] = [];
    ws.onMessage = async (text) => {
      const m = JSON.parse(text) as { i?: number };
      if (m.i === undefined) return; // ready
      got.push(m.i);
      if (m.i === 0) await wait(700); // several ping intervals while paused
    };
    await wait(1200);
    expect(got).toEqual(Array.from({ length: 40 }, (_, i) => i));
    expect(await Promise.race([ws.closed.then(() => "closed"), wait(10).then(() => "open")])).toBe("open");
    ws.close();
    expect((await ws.closed).code).toBe(1000);
  });

  it("reports the HTTP status of a refused upgrade", async () => {
    const f = await wsFake(() => {});
    f.refuse.set(1, 403);
    const err = await dial(f.url.replace("http", "ws") + "/v1/stream", { headers: {}, timeoutMs: 2000, maxMessageBytes: 1024 }).catch((e: unknown) => e);
    expect(err).toBeInstanceOf(HandshakeError);
    expect((err as HandshakeError).status).toBe(403);
  });

  it("messages received just before a close are still handed over", async () => {
    const f = await wsFake(async (c) => {
      c.send({ last: true });
      c.close(4008, "slow");
    });
    const ws = await dial(f.url.replace("http", "ws") + "/v1/stream", { headers: {}, timeoutMs: 2000, maxMessageBytes: 1024 });
    const got: string[] = [];
    ws.onMessage = async (t) => {
      await wait(50); // the close arrives while this message is still being handled
      got.push(t);
    };
    const info = await ws.closed;
    expect(info.code).toBe(4008);
    expect(got.some((t) => t.includes("last"))).toBe(true);
  });

  it("subscribe fails at once when there is no token file", async () => {
    const f = await wsFake(() => {});
    const c = new MeteorCloud(
      { endpoint: f.url, tokenFile: join(mkdtempSync(join(tmpdir(), "mc-")), "missing"), timeoutSeconds: 4 },
      { logger: silentLogger },
    );
    const start = Date.now();
    await expect(c.telemetry.subscribe("energy.x")).rejects.toBeInstanceOf(ConfigurationError);
    expect(Date.now() - start).toBeLessThan(2000);
    await c.close();
  });
});
