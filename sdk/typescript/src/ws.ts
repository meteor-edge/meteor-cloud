// A small WebSocket client (RFC 6455) for the live connection, on node:http and
// node:https, so the SDK can send the Authorization header, use the private CA,
// see the HTTP status of a refused upgrade and apply backpressure. It speaks only
// what the data plane needs: text messages, ping, pong and close.
import { createHash, randomBytes } from "node:crypto";
import http from "node:http";
import https from "node:https";
import type { Duplex } from "node:stream";

const GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11";
const OP_CONT = 0x0;
const OP_TEXT = 0x1;
const OP_BINARY = 0x2;
const OP_CLOSE = 0x8;
const OP_PING = 0x9;
const OP_PONG = 0xa;

/** The upgrade was answered with an HTTP status instead of 101. */
export class HandshakeError extends Error {
  readonly status: number;
  constructor(status: number, message: string) {
    super(message);
    this.name = "HandshakeError";
    this.status = status;
  }
}

export interface DialOptions {
  headers: Record<string, string>;
  ca?: Buffer;
  timeoutMs: number;
  maxMessageBytes: number;
  /** Ping interval; a pong must arrive before the next ping (default 20 s). */
  pingMs?: number;
  signal?: AbortSignal;
}

export interface CloseInfo {
  /** 1006 when the connection ended without a close frame. */
  code: number;
  reason: string;
}

export type MessageHandler = (text: string) => void | Promise<void>;

/**
 * One open connection. Messages are handed to onMessage one at a time, in
 * order; while a handler's promise is pending, more messages queue and once a
 * few are queued the socket stops reading (backpressure).
 */
export class WsConnection {
  private handler: MessageHandler | undefined;
  /**
   * Resolves once, when the connection is gone and the messages that arrived
   * before that were handed to onMessage.
   */
  readonly closed: Promise<CloseInfo>;
  /** Aborts as soon as the connection is gone, before queued messages are handled. */
  readonly gone: AbortSignal;
  private readonly goneCtl = new AbortController();

  private readonly socket: Duplex;
  private buffer: Buffer = Buffer.alloc(0);
  private fragments: Buffer[] = [];
  private fragmentBytes = 0;
  private queue: string[] = [];
  private draining = false;
  private ended = false;
  private closeSent = false;
  private closeInfo: CloseInfo = { code: 1006, reason: "" };
  private resolveClosed!: (info: CloseInfo) => void;
  private pingTimer: NodeJS.Timeout | undefined;
  private awaitingPong = false;
  private paused = false;
  private readonly maxMessageBytes: number;

  constructor(socket: Duplex, head: Buffer, maxMessageBytes: number, pingMs: number) {
    this.socket = socket;
    this.maxMessageBytes = maxMessageBytes;
    this.closed = new Promise((r) => (this.resolveClosed = r));
    this.gone = this.goneCtl.signal;
    socket.on("data", (chunk: Buffer) => this.receive(chunk));
    socket.on("close", () => this.finish());
    socket.on("error", () => this.finish());
    socket.on("end", () => this.finish());
    if (pingMs > 0) {
      this.pingTimer = setInterval(() => {
        // While reading is paused for backpressure a pong cannot be read, so a
        // missing one says nothing; MeteorCloud ends a reader that stays too
        // slow with 4008, which the SDK sees once it reads again.
        if (this.paused) return;
        if (this.awaitingPong) {
          // No pong since the last ping: the connection died without a close.
          this.destroy();
          return;
        }
        this.awaitingPong = true;
        this.frame(OP_PING, Buffer.alloc(0));
      }, pingMs);
      this.pingTimer.unref();
    }
    if (head.length > 0) this.receive(head);
  }

  /**
   * Receives messages one at a time. Messages that arrived before it was set
   * (the upgrade answer can carry the first frames) are handed over then.
   */
  set onMessage(fn: MessageHandler) {
    this.handler = fn;
    if (this.draining) return;
    if (this.queue.length > 0) void this.drain();
    else if (this.ended) this.resolveClosed(this.closeInfo);
  }

  /** Sends a text message. Returns false when the connection is already closing. */
  send(text: string): boolean {
    if (this.ended || this.closeSent) return false;
    this.frame(OP_TEXT, Buffer.from(text, "utf8"));
    return true;
  }

  /** Starts the closing handshake; the socket ends after the answer or 2 s. */
  close(code = 1000, reason = ""): void {
    if (this.ended || this.closeSent) return;
    this.closeSent = true;
    const r = Buffer.from(reason, "utf8").subarray(0, 120);
    const payload = Buffer.alloc(2 + r.length);
    payload.writeUInt16BE(code, 0);
    r.copy(payload, 2);
    this.frame(OP_CLOSE, payload);
    setTimeout(() => this.destroy(), 2000).unref();
  }

  /** Ends the connection at once. */
  destroy(): void {
    this.socket.destroy();
    this.finish();
  }

  private frame(op: number, payload: Buffer): void {
    const mask = randomBytes(4);
    let header: Buffer;
    if (payload.length < 126) {
      header = Buffer.from([0x80 | op, 0x80 | payload.length]);
    } else if (payload.length < 65536) {
      header = Buffer.alloc(4);
      header[0] = 0x80 | op;
      header[1] = 0x80 | 126;
      header.writeUInt16BE(payload.length, 2);
    } else {
      header = Buffer.alloc(10);
      header[0] = 0x80 | op;
      header[1] = 0x80 | 127;
      header.writeBigUInt64BE(BigInt(payload.length), 2);
    }
    const masked = Buffer.alloc(payload.length);
    for (let i = 0; i < payload.length; i++) masked[i] = payload[i]! ^ mask[i & 3]!;
    this.socket.write(Buffer.concat([header, mask, masked]));
  }

  private receive(chunk: Buffer): void {
    this.buffer = this.buffer.length === 0 ? chunk : Buffer.concat([this.buffer, chunk]);
    while (!this.ended) {
      const b = this.buffer;
      if (b.length < 2) return;
      const fin = (b[0]! & 0x80) !== 0;
      const op = b[0]! & 0x0f;
      const masked = (b[1]! & 0x80) !== 0;
      let len = b[1]! & 0x7f;
      let offset = 2;
      if (len === 126) {
        if (b.length < 4) return;
        len = b.readUInt16BE(2);
        offset = 4;
      } else if (len === 127) {
        if (b.length < 10) return;
        const big = b.readBigUInt64BE(2);
        if (big > BigInt(this.maxMessageBytes)) return this.fail(1009, "message too big");
        len = Number(big);
        offset = 10;
      }
      if (masked) return this.fail(1002, "masked frame from server");
      if (len > this.maxMessageBytes) return this.fail(1009, "message too big");
      if (b.length < offset + len) return;
      const payload = b.subarray(offset, offset + len);
      this.buffer = b.subarray(offset + len);
      this.handle(fin, op, Buffer.from(payload));
    }
  }

  private handle(fin: boolean, op: number, payload: Buffer): void {
    switch (op) {
      case OP_PING:
        this.frame(OP_PONG, payload);
        return;
      case OP_PONG:
        this.awaitingPong = false;
        return;
      case OP_CLOSE: {
        const code = payload.length >= 2 ? payload.readUInt16BE(0) : 1005;
        this.closeInfo = { code, reason: payload.subarray(2).toString("utf8") };
        if (!this.closeSent) {
          this.closeSent = true;
          this.frame(OP_CLOSE, payload.subarray(0, 2));
        }
        this.socket.end();
        this.finish();
        return;
      }
      case OP_TEXT:
      case OP_BINARY:
      case OP_CONT: {
        if (op !== OP_CONT) {
          this.fragments = [];
          this.fragmentBytes = 0;
        }
        this.fragments.push(payload);
        this.fragmentBytes += payload.length;
        if (this.fragmentBytes > this.maxMessageBytes) return this.fail(1009, "message too big");
        if (!fin) return;
        const text = Buffer.concat(this.fragments).toString("utf8");
        this.fragments = [];
        this.fragmentBytes = 0;
        this.enqueue(text);
        return;
      }
      default:
        this.fail(1002, "unknown opcode");
    }
  }

  private enqueue(text: string): void {
    this.queue.push(text);
    if (this.queue.length >= 16 && !this.paused) {
      this.paused = true;
      this.socket.pause();
    }
    if (!this.draining && this.handler) void this.drain();
  }

  private async drain(): Promise<void> {
    this.draining = true;
    while (this.queue.length > 0) {
      const text = this.queue.shift()!;
      try {
        await this.handler!(text);
      } catch {
        // a handler error must not stop the connection
      }
      if (this.paused && this.queue.length < 4 && !this.ended) {
        this.paused = false;
        this.awaitingPong = false;
        this.socket.resume();
      }
    }
    this.draining = false;
    if (this.ended) this.resolveClosed(this.closeInfo);
  }

  private fail(code: number, reason: string): void {
    this.close(code, reason);
    this.closeInfo = { code, reason };
    this.queue = [];
    this.destroy();
  }

  private finish(): void {
    if (this.ended) return;
    this.ended = true;
    clearInterval(this.pingTimer);
    this.goneCtl.abort();
    // Messages already received are still handed over (once onMessage is set);
    // drain resolves closed then.
    if (this.draining) return;
    if (this.queue.length === 0) this.resolveClosed(this.closeInfo);
    else if (this.handler) void this.drain();
  }
}

/** Opens a WebSocket. Rejects with HandshakeError for an HTTP answer, or a network error. */
export function dial(url: string, options: DialOptions): Promise<WsConnection> {
  const u = new URL(url);
  const secure = u.protocol === "wss:";
  const key = randomBytes(16).toString("base64");
  const headers = {
    ...options.headers,
    Connection: "Upgrade",
    Upgrade: "websocket",
    "Sec-WebSocket-Key": key,
    "Sec-WebSocket-Version": "13",
  };
  const target = new URL(url);
  target.protocol = secure ? "https:" : "http:";
  return new Promise((resolve, reject) => {
    let settled = false;
    const settle = (fn: () => void) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      options.signal?.removeEventListener("abort", onAbort);
      fn();
    };
    const req = (secure ? https : http).request(target, {
      method: "GET",
      headers,
      ...(secure ? { ca: options.ca, minVersion: "TLSv1.2" as const } : {}),
      agent: false,
    });
    const timer = setTimeout(() => {
      req.destroy(new Error(`no answer within ${options.timeoutMs} ms`));
    }, options.timeoutMs);
    const onAbort = () => {
      req.destroy();
      settle(() => reject(options.signal!.reason));
    };
    options.signal?.addEventListener("abort", onAbort, { once: true });
    req.on("error", (err) => settle(() => reject(err)));
    req.on("response", (res) => {
      const chunks: Buffer[] = [];
      res.on("data", (c: Buffer) => chunks.length < 64 && chunks.push(c));
      res.on("end", () => {
        const status = res.statusCode ?? 0;
        settle(() => reject(new HandshakeError(status, `refused with HTTP ${status}: ${Buffer.concat(chunks).toString("utf8").slice(0, 300)}`)));
      });
      res.on("error", (err) => settle(() => reject(err)));
    });
    req.on("upgrade", (res, socket, head) => {
      const expected = createHash("sha1").update(key + GUID).digest("base64");
      if (res.headers["sec-websocket-accept"] !== expected) {
        socket.destroy();
        settle(() => reject(new Error("bad Sec-WebSocket-Accept in the upgrade answer")));
        return;
      }
      socket.setNoDelay?.(true);
      const conn = new WsConnection(socket, head, options.maxMessageBytes, options.pingMs ?? 20_000);
      settle(() => resolve(conn));
    });
    req.end();
  });
}
