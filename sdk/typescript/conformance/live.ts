// Ops for live subscriptions and commands (see runner.ts).
import { CommandError, CommandTimeoutError, type Command } from "../src/index.js";
import { capabilities, eventMap, extraErrorClasses, extraOps, type Outcome, type Runner, type Step } from "./runner.js";

capabilities.push("commands", "live", "ws_commands");
// CommandTimeoutError is also a CommandError, so it is tested first.
extraErrorClasses.push([CommandTimeoutError, "command_timeout"], [CommandError, "command"]);

const str = (s: Step, k: string): string | undefined => (typeof s[k] === "string" ? (s[k] as string) : undefined);
const num = (s: Step, k: string): number | undefined => (typeof s[k] === "number" ? (s[k] as number) : undefined);
const wait = (ms: number) => new Promise((r) => setTimeout(r, ms));
const nested = (s: Step): Step[] => (Array.isArray(s["during"]) ? (s["during"] as Step[]) : []);

function commandMap(c: Command): Outcome {
  return {
    id: c.id,
    name: c.name,
    payload: c.payload,
    state: c.state,
    application: c.application,
    device_id: c.deviceId,
    result: c.result,
    error: c.error,
    attempts: c.attempts,
  };
}

function commandId(r: Runner, s: Step): string {
  const id = str(s, "id");
  return id && id !== "$last" ? id : r.lastCommand;
}

extraOps["subscribe"] = async (r, s, outcome) => {
  outcome["during"] = [];
  const sub = await r.streams(s).subscribe(str(s, "stream") ?? "", {
    deviceId: str(s, "device_id"),
    application: str(s, "application"),
  });
  try {
    outcome["during"] = await r.run(nested(s));
    const signal = AbortSignal.timeout(num(s, "timeout_ms") ?? 5000);
    const events: Outcome[] = [];
    while (events.length < (num(s, "count") ?? 1)) {
      let ev;
      try {
        ev = await sub.next(signal);
      } catch (err) {
        if (signal.aborted) break;
        throw err;
      }
      events.push(eventMap(ev));
      await wait(num(s, "read_delay_ms") ?? 0);
    }
    await wait(num(s, "hold_ms") ?? 0);
    return { events };
  } finally {
    sub.close();
  }
};

extraOps["send_command"] = async (r, s) => {
  const cmd = await r.client(str(s, "client") ?? "").commands.send(
    str(s, "application") ?? "",
    str(s, "name") ?? "",
    (s["payload"] as Record<string, unknown> | undefined) ?? {},
    {
      deviceId: str(s, "device_id"),
      timeoutSeconds: num(s, "timeout_s"),
      expiresInSeconds: num(s, "expires_in_s"),
      maxAttempts: num(s, "max_attempts"),
      idempotencyKey: str(s, "idempotency_key"),
    },
  );
  r.lastCommand = cmd.id;
  return commandMap(cmd);
};

extraOps["get_command"] = async (r, s) => commandMap(await r.client(str(s, "client") ?? "").commands.get(commandId(r, s)));

extraOps["wait_command"] = async (r, s) => {
  const ms = num(s, "timeout_ms");
  return commandMap(
    await r.client(str(s, "client") ?? "").commands.wait(commandId(r, s), ms ? { timeoutSeconds: ms / 1000 } : {}),
  );
};

extraOps["call_command"] = async (r, s) => {
  const result = await r.client(str(s, "client") ?? "").commands.call(
    str(s, "application") ?? "",
    str(s, "name") ?? "",
    (s["payload"] as Record<string, unknown> | undefined) ?? {},
    { deviceId: str(s, "device_id"), timeoutSeconds: num(s, "timeout_s") ?? 60 },
  );
  return { result };
};

extraOps["handle_commands"] = async (r, s, outcome) => {
  outcome["during"] = [];
  const name = str(s, "client") ?? "";
  const c = r.client(name);
  const calls: Outcome[] = [];
  for (const [cmdName, raw] of Object.entries((s["handlers"] ?? {}) as Record<string, Step>)) {
    c.commands.handle(cmdName, async (cmd) => {
      calls.push({ name: cmd.name, id: cmd.id, payload: cmd.payload });
      await wait(num(raw, "sleep_ms") ?? 0);
      if ("fail" in raw) throw new Error(String(raw["fail"]));
      if (raw["echo"] === true) return cmd.payload;
      return raw["result"];
    });
  }
  c.start();
  try {
    outcome["during"] = await r.run(nested(s));
    const deadline = Date.now() + (num(s, "timeout_ms") ?? 5000);
    while (Date.now() < deadline && calls.length < (num(s, "count") ?? 1)) await wait(20);
    await wait(num(s, "hold_ms") ?? 0);
  } finally {
    await c.close();
    r.clients.delete(name);
  }
  return { calls: [...calls] };
};
