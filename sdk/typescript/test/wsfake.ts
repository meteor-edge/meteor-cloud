// A scripted WebSocket server for unit tests: one script per connection,
// answers command acks, refuses upgrades on request.
import { createHash } from "node:crypto";
import http from "node:http";
import type { AddressInfo } from "node:net";
import type { Duplex } from "node:stream";
import { afterEach } from "vitest";

const GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11";

export class ServerConn {
  readonly frames: Array<Record<string, unknown>> = [];
  private waiters: Array<() => void> = [];
  closed = false;
  readonly socket: Duplex;
  private buf = Buffer.alloc(0);

  constructor(socket: Duplex) {
    this.socket = socket;
    socket.on("data", (d: Buffer) => this.receive(d));
    socket.on("close", () => {
      this.closed = true;
      this.wake();
    });
    socket.on("error", () => {});
  }

  private wake() {
    for (const w of this.waiters.splice(0)) w();
  }

  private receive(d: Buffer) {
    this.buf = Buffer.concat([this.buf, d]);
    for (;;) {
      const b = this.buf;
      if (b.length < 2) return;
      const op = b[0]! & 0x0f;
      let len = b[1]! & 0x7f;
      let off = 2;
      if (len === 126) {
        if (b.length < 4) return;
        len = b.readUInt16BE(2);
        off = 4;
      } else if (len === 127) {
        if (b.length < 10) return;
        len = Number(b.readBigUInt64BE(2));
        off = 10;
      }
      if (b.length < off + 4 + len) return;
      const mask = b.subarray(off, off + 4);
      const payload = Buffer.from(b.subarray(off + 4, off + 4 + len));
      for (let i = 0; i < payload.length; i++) payload[i]! ^= mask[i & 3]!;
      this.buf = b.subarray(off + 4 + len);
      if (op === 1) {
        this.frames.push(JSON.parse(payload.toString("utf8")) as Record<string, unknown>);
        this.wake();
      } else if (op === 9) {
        this.raw(0xa, payload);
      } else if (op === 8) {
        this.raw(8, payload.subarray(0, 2));
        this.socket.end();
      }
    }
  }

  raw(op: number, payload: Buffer) {
    if (this.closed) return;
    let header: Buffer;
    if (payload.length < 126) header = Buffer.from([0x80 | op, payload.length]);
    else if (payload.length < 65536) {
      header = Buffer.from([0x80 | op, 126, 0, 0]);
      header.writeUInt16BE(payload.length, 2);
    } else {
      header = Buffer.alloc(10);
      header[0] = 0x80 | op;
      header[1] = 127;
      header.writeBigUInt64BE(BigInt(payload.length), 2);
    }
    this.socket.write(Buffer.concat([header, payload]));
  }

  send(v: unknown) {
    this.raw(1, Buffer.from(JSON.stringify(v)));
  }

  close(code: number, reason = "") {
    const p = Buffer.alloc(2 + Buffer.byteLength(reason));
    p.writeUInt16BE(code, 0);
    p.write(reason, 2);
    this.raw(8, p);
    setTimeout(() => this.socket.destroy(), 50);
  }

  /** The next client frame with this op, at or after index from. */
  async await(op: string, timeoutMs = 3000): Promise<Record<string, unknown>> {
    const deadline = Date.now() + timeoutMs;
    let seen = 0;
    for (;;) {
      for (; seen < this.frames.length; seen++) {
        const f = this.frames[seen]!;
        if (f["op"] === op && !(f as { _taken?: boolean })._taken) {
          (f as { _taken?: boolean })._taken = true;
          return f;
        }
      }
      if (this.closed || Date.now() > deadline) throw new Error(`no ${op} frame`);
      await new Promise<void>((r) => {
        this.waiters.push(r);
        setTimeout(r, 50);
      });
    }
  }
}

export interface WsFake {
  url: string;
  conns: ServerConn[];
  tokens: string[];
  acks: Array<Record<string, unknown>>;
  refuse: Map<number, number>;
  ackStatus: number;
  ackState: string;
}

const servers: http.Server[] = [];
afterEach(async () => {
  await Promise.all(
    servers.splice(0).map((s) => {
      s.closeAllConnections();
      return new Promise((r) => s.close(r));
    }),
  );
});

export function event(sub: unknown, i: number) {
  return {
    type: "event",
    subscription: sub,
    event: { id: `e${i}`, stream: "energy.metrics", kind: "telemetry", time: "2026-12-19T10:00:00Z", data: { i } },
  };
}

export function commandFrame(id: string, name: string, payload: Record<string, unknown> = {}) {
  return { type: "command", command: { id, name, payload, state: "DISPATCHED" } };
}

/** Starts the server; script runs for connection n (1-based) after "ready" was sent. */
export async function wsFake(script: (c: ServerConn, n: number) => void | Promise<void>): Promise<WsFake> {
  const f: WsFake = { url: "", conns: [], tokens: [], acks: [], refuse: new Map(), ackStatus: 0, ackState: "RECEIVED" };
  const sockets = new Set<Duplex>();
  const server = http.createServer((req, res) => {
    const chunks: Buffer[] = [];
    req.on("data", (c: Buffer) => chunks.push(c));
    req.on("end", () => {
      const m = /^\/v1\/commands\/([^/]+)\/ack$/.exec(req.url ?? "");
      if (req.method === "POST" && m) {
        const body = JSON.parse(Buffer.concat(chunks).toString("utf8")) as Record<string, unknown>;
        f.acks.push({ ...body, id: decodeURIComponent(m[1]!) });
        res.writeHead(f.ackStatus || 200, { "Content-Type": "application/json" });
        res.end(JSON.stringify(f.ackStatus ? { error: { code: "refused", message: "refused" } } : { id: m[1], state: f.ackState }));
        return;
      }
      res.writeHead(404, { "Content-Type": "application/json" });
      res.end(JSON.stringify({ error: { code: "not_found", message: "not found" } }));
    });
  });
  server.on("upgrade", (req, socket: Duplex) => {
    sockets.add(socket);
    socket.on("close", () => sockets.delete(socket));
    f.tokens.push(String(req.headers.authorization ?? ""));
    const n = f.tokens.length;
    const status = f.refuse.get(n);
    if (status) {
      const body = JSON.stringify({ error: { code: "refused", message: "refused" } });
      socket.end(`HTTP/1.1 ${status} Refused\r\nContent-Type: application/json\r\nContent-Length: ${body.length}\r\nConnection: close\r\n\r\n${body}`);
      return;
    }
    const accept = createHash("sha1").update(String(req.headers["sec-websocket-key"]) + GUID).digest("base64");
    socket.write(`HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: ${accept}\r\n\r\n`);
    const c = new ServerConn(socket);
    f.conns.push(c);
    c.send({ type: "ready", identity: {} });
    void Promise.resolve(script(c, n)).catch(() => {});
  });
  servers.push(server);
  server.on("close", () => sockets.forEach((s) => s.destroy()));
  await new Promise<void>((r) => server.listen(0, "127.0.0.1", r));
  f.url = `http://127.0.0.1:${(server.address() as AddressInfo).port}`;
  const close = server.close.bind(server);
  server.close = ((cb?: (err?: Error) => void) => {
    sockets.forEach((s) => s.destroy());
    return close(cb);
  }) as typeof server.close;
  return f;
}
