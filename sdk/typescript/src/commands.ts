import { ClosedError, CommandError, CommandTimeoutError, MeteorCloudError, AuthenticationError, NotFoundError, PermissionDeniedError, ValidationError } from "./errors.js";
import { randomKey } from "./ids.js";
import type { Logger } from "./log.js";
import { commandDone, commandFromWire, type Command } from "./models.js";
import { checkData, type CallOptions } from "./streams.js";
import { sleep, type Transport } from "./transport.js";

/**
 * Handles one command. Its result becomes the command result (a value that is
 * not a JSON object is sent as `{ value }`); a thrown error marks the command
 * failed with its text. `signal` aborts when the client closes and the handler
 * outlasted the drain time.
 *
 * A command can be delivered more than once (after a reconnect, for example),
 * so a handler should be safe to repeat.
 */
export type CommandHandler = (command: Command, signal: AbortSignal) => unknown;

export interface SendOptions extends CallOptions {
  /** Targets the copy of the application on one device. */
  deviceId?: string;
  /** Seconds the target may take once it has the command (default 60). */
  timeoutSeconds?: number;
  /** Seconds MeteorCloud keeps trying to deliver it (default 3600). */
  expiresInSeconds?: number;
  /** Limits deliveries; 0 redelivers until the command expires. */
  maxAttempts?: number;
  /** Makes send safe to repeat; the same key returns the existing command. Default: a new key, reused for the SDK's own retries. */
  idempotencyKey?: string;
}

export interface WaitOptions extends CallOptions {
  /** Seconds to wait before CommandTimeoutError (default: no limit). */
  timeoutSeconds?: number;
}

export interface CommandCallOptions extends CallOptions {
  deviceId?: string;
  /** Seconds for the whole call (default 60). */
  timeoutSeconds?: number;
}

/** Internal view of the client the commands need. */
export interface CommandsHost {
  readonly http: Transport;
  readonly log: Logger;
  checkOpen(): void;
}

interface Outcome {
  status: "succeeded" | "failed";
  result?: Record<string, unknown>;
  error?: string;
}

/** Waits for p, at most ms; reports whether the time ran out. The timer never outlives the wait. */
async function within(p: Promise<unknown>, ms: number): Promise<boolean> {
  let timer: NodeJS.Timeout | undefined;
  const late = new Promise<boolean>((r) => (timer = setTimeout(() => r(true), ms)));
  try {
    return await Promise.race([p.then(() => false), late]);
  } finally {
    clearTimeout(timer);
  }
}

const MAX_RUNNING = 8;
const MAX_FINISHED = 1000;
const wholeSeconds = (s: number) => Math.max(1, Math.floor(s));

/** Sends commands to applications and handles commands sent to this one: `client.commands`. */
export class Commands {
  private readonly host: CommandsHost;
  private readonly handlers = new Map<string, CommandHandler>();
  private readonly running = new Map<string, Promise<void>>();
  private readonly finished = new Map<string, Outcome>(); // insertion order = age
  private closing = false;
  private active = 0;
  private readonly slotWaiters: Array<() => void> = [];
  private readonly abort = new AbortController();

  constructor(host: CommandsHost) {
    this.host = host;
  }

  /** Sends a command to an application of the same organization and resolves at once. Follow it with wait, or use call. */
  async send(application: string, name: string, payload: Record<string, unknown> = {}, options: SendOptions = {}): Promise<Command> {
    this.host.checkOpen();
    const body: Record<string, unknown> = {
      application,
      name,
      payload: checkData(payload),
      idempotency_key: options.idempotencyKey || randomKey(),
    };
    if (options.deviceId) body["device_id"] = options.deviceId;
    if (options.timeoutSeconds) body["timeout_seconds"] = wholeSeconds(options.timeoutSeconds);
    if (options.expiresInSeconds) body["expires_in_seconds"] = wholeSeconds(options.expiresInSeconds);
    if (options.maxAttempts) body["max_attempts"] = options.maxAttempts;
    const raw = await this.host.http.request<Record<string, unknown>>("POST", "/v1/commands", undefined, body, options.signal);
    return commandFromWire(raw ?? {});
  }

  /** A command, for its issuer or its target. */
  async get(id: string, options: CallOptions = {}): Promise<Command> {
    this.host.checkOpen();
    const raw = await this.host.http.request<Record<string, unknown>>(
      "GET",
      `/v1/commands/${encodeURIComponent(id)}`,
      undefined,
      undefined,
      options.signal,
    );
    return commandFromWire(raw ?? {});
  }

  /**
   * Waits until the command is SUCCEEDED, FAILED or TIMEOUT and returns it.
   * With timeoutSeconds it throws CommandTimeoutError after that long, with the
   * command as last seen in `command`.
   */
  async wait(id: string, options: WaitOptions = {}): Promise<Command> {
    const limit = options.timeoutSeconds;
    const timer = limit ? AbortSignal.timeout(limit * 1000) : undefined;
    const signal = timer ? (options.signal ? AbortSignal.any([options.signal, timer]) : timer) : options.signal;
    let last: Command | undefined;
    let pause = 200;
    for (;;) {
      try {
        last = await this.get(id, { signal });
        if (commandDone(last)) return last;
        await sleep(pause, signal);
      } catch (err) {
        if (timer?.aborted && !options.signal?.aborted) {
          throw new CommandTimeoutError(`Command ${id} is still ${last?.state ?? "unknown"} after ${limit} s`, {
            code: "wait_timeout",
            command: last,
          });
        }
        throw err;
      }
      pause = Math.min(pause * 1.5, 2000);
    }
  }

  /**
   * Sends a command, waits for it and returns its result. A command that does
   * not succeed throws CommandError whose code is the final state in lower case
   * ("failed", "timeout") and whose `command` holds the details.
   */
  async call(
    application: string,
    name: string,
    payload: Record<string, unknown> = {},
    options: CommandCallOptions = {},
  ): Promise<Record<string, unknown>> {
    const timeout = options.timeoutSeconds && options.timeoutSeconds > 0 ? options.timeoutSeconds : 60;
    const sent = await this.send(application, name, payload, {
      deviceId: options.deviceId,
      timeoutSeconds: timeout,
      expiresInSeconds: timeout,
      signal: options.signal,
    });
    const cmd = await this.wait(sent.id, { timeoutSeconds: timeout + 15, signal: options.signal });
    if (cmd.state !== "SUCCEEDED") {
      throw new CommandError(cmd.error || `Command ended as ${cmd.state}`, { code: cmd.state.toLowerCase(), command: cmd });
    }
    return cmd.result ?? {};
  }

  /**
   * Registers the handler for commands called name. "*" handles every command
   * without a handler of its own. Commands are taken once the live connection is
   * up (client.start, client.run, or a subscribe); register handlers before
   * that. Until a handler exists, commands are left to MeteorCloud, which
   * delivers them again.
   */
  handle(name: string, handler: CommandHandler): void {
    this.handlers.set(name, handler);
  }

  /** @internal Called by the live connection for each delivered command. */
  onCommand(raw: Record<string, unknown>): void {
    if (this.handlers.size === 0) return;
    const cmd = commandFromWire(raw);
    // Closing: a new command is left unacknowledged and MeteorCloud delivers it
    // again to the next connection.
    if (this.closing || this.running.has(cmd.id)) return;
    const done = this.finished.get(cmd.id);
    const task = (async () => {
      if (done) {
        // Delivered again because the final acknowledgement was lost: repeat the
        // acknowledgement, do not run the handler twice.
        await this.ack(cmd.id, done.status, done.result, done.error);
        return;
      }
      await this.execute(cmd);
    })()
      .catch((err: unknown) => this.host.log.error("command handling failed", { command_id: cmd.id, error: String(err) }))
      .finally(() => this.running.delete(cmd.id));
    this.running.set(cmd.id, task);
  }

  private async slot(): Promise<boolean> {
    while (this.active >= MAX_RUNNING) {
      if (this.abort.signal.aborted) return false;
      await new Promise<void>((r) => this.slotWaiters.push(r));
    }
    if (this.abort.signal.aborted) return false;
    this.active++;
    return true;
  }

  private release(): void {
    this.active--;
    this.slotWaiters.shift()?.();
  }

  private async execute(cmd: Command): Promise<void> {
    const handler = this.handlers.get(cmd.name) ?? this.handlers.get("*");
    let outcome: Outcome;
    if (!handler) {
      if (!(await this.received(cmd))) return;
      outcome = { status: "failed", error: `This application has no handler for command "${cmd.name}"` };
    } else {
      // A slot first, then "received": the command's time limit starts at
      // "received", so it must not run out while the command waits for a slot.
      if (!(await this.slot())) return;
      try {
        // Closing: leave a command that waited for a slot unacknowledged, so
        // MeteorCloud delivers it to the next connection.
        if (this.closing) return;
        if (!(await this.received(cmd))) return;
        await this.ack(cmd.id, "executing");
        outcome = await this.call_(handler, cmd);
      } finally {
        this.release();
      }
    }
    this.finished.set(cmd.id, outcome);
    while (this.finished.size > MAX_FINISHED) this.finished.delete(this.finished.keys().next().value!);
    await this.ack(cmd.id, outcome.status, outcome.result, outcome.error);
  }

  private async call_(handler: CommandHandler, cmd: Command): Promise<Outcome> {
    let value: unknown;
    try {
      value = await handler(cmd, this.abort.signal);
    } catch (err) {
      this.host.log.warn("command handler failed", { command: cmd.name, command_id: cmd.id, error: String(err) });
      return { status: "failed", error: err instanceof Error ? `${err.name}: ${err.message}` : String(err) };
    }
    if (value === undefined || value === null) return { status: "succeeded" };
    const result = typeof value === "object" && !Array.isArray(value) ? (value as Record<string, unknown>) : { value };
    try {
      checkData(result);
    } catch (err) {
      return { status: "failed", error: `the handler's result is not JSON: ${(err as Error).message}` };
    }
    return { status: "succeeded", result };
  }

  /**
   * Tells MeteorCloud the command arrived; false means do not run it. Only a
   * clear refusal stops the command. When the answer is lost the service may
   * have recorded the receipt and will not send the command again, so it runs.
   * When the answer shows the command already moved past RECEIVED (an instance
   * is executing it or finished it, or it timed out), it does not run.
   */
  private async received(cmd: Command): Promise<boolean> {
    let answer: Record<string, unknown> | undefined;
    try {
      answer = await this.ackRaw(cmd.id, "received");
    } catch (err) {
      if (this.abort.signal.aborted) return false; // the client is closing
      for (const refusal of [AuthenticationError, PermissionDeniedError, NotFoundError, ValidationError]) {
        if (err instanceof refusal) {
          this.host.log.warn("command refused by MeteorCloud; not running it", { command_id: cmd.id, error: err.code });
          return false;
        }
      }
      this.host.log.warn("command receipt not confirmed; running it anyway", {
        command_id: cmd.id,
        error: err instanceof MeteorCloudError ? err.code : String(err),
      });
      return true;
    }
    const state = typeof answer?.["state"] === "string" ? answer["state"] : "";
    if (state && state !== "RECEIVED") {
      this.host.log.warn(`command already ${state} on MeteorCloud; not running it`, { command_id: cmd.id });
      return false;
    }
    return true;
  }

  private async ack(id: string, status: string, result?: Record<string, unknown>, error?: string): Promise<void> {
    try {
      await this.ackRaw(id, status, result, error);
    } catch (err) {
      this.host.log.warn("command acknowledgement failed", { command_id: id, status, error: String(err) });
    }
  }

  private ackRaw(id: string, status: string, result?: Record<string, unknown>, error?: string): Promise<Record<string, unknown>> {
    const body: Record<string, unknown> = { status };
    if (result !== undefined) body["result"] = result;
    if (error) body["error"] = error.slice(0, 2000);
    // No abort signal: a handler that finishes while the client closes still
    // reports its result; the retry time bounds the call.
    return this.host.http.request("POST", `/v1/commands/${encodeURIComponent(id)}/ack`, undefined, body);
  }

  /** @internal Whether any handler is registered. */
  get hasHandlers(): boolean {
    return this.handlers.size > 0;
  }

  /**
   * @internal Stops taking commands, waits up to timeoutMs for running handlers,
   * then aborts the signal of the ones still running and gives them 5 s more to
   * report. A command whose handler never reports ends in TIMEOUT on the
   * service (it is not delivered again once received).
   */
  async drain(timeoutMs: number): Promise<void> {
    this.closing = true;
    const all = Promise.allSettled([...this.running.values()]);
    const timedOut = await within(all, timeoutMs);
    this.abort.abort(new ClosedError("The client is closing", { code: "closed" }));
    for (const w of this.slotWaiters.splice(0)) w();
    if (timedOut) await within(all, 5000);
  }
}
