// Simulates the heat pumps of a few houses and publishes their data with the
// MeteorCloud TypeScript SDK, one device-scoped credential per device, so each
// device's page in the console shows its own heating charts. It is the
// TypeScript version of sdk/python/examples/heating-sim and uses the same
// streams, fields and message ids.
//
//   npm run build
//   node examples/heating-sim/sim.ts --tokens ../python/examples/heating-sim/tokens --backfill 24
//
// Each *.token file (made by the Python example's setup.sh) is one device.
import { createHash } from "node:crypto";
import { readdirSync } from "node:fs";
import { basename, join } from "node:path";
import { parseArgs } from "node:util";
import { pathToFileURL } from "node:url";
import { configFromEnv, MeteorCloud, type Message } from "@meteorcloud/sdk";

export const METRICS_STREAM = "heating.metrics";
export const EVENTS_STREAM = "heating.events";
const FAULT_DEVICE = 4; // the fifth device
const HYSTERESIS_C = 0.4;
const COP = 3.0; // heat out per kW of electricity

// Matches the Python simulator, so both store the same history once.
const ID_NAMESPACE = Buffer.from("6f1c2d6e3b0a4c559a430e4d1f7c8a21", "hex");

/** A small seeded random generator (sfc32), seeded from a SHA-256 of the seed text. */
export class Rand {
  private a: number;
  private b: number;
  private c: number;
  private d: number;

  constructor(seed: string) {
    const h = createHash("sha256").update(seed).digest();
    this.a = h.readUInt32BE(0);
    this.b = h.readUInt32BE(4);
    this.c = h.readUInt32BE(8);
    this.d = h.readUInt32BE(12);
    for (let i = 0; i < 12; i++) this.next();
  }

  /** A float in [0, 1). */
  next(): number {
    const t = (((this.a + this.b) | 0) + this.d) | 0;
    this.d = (this.d + 1) | 0;
    this.a = this.b ^ (this.b >>> 9);
    this.b = (this.c + (this.c << 3)) | 0;
    this.c = (this.c << 21) | (this.c >>> 11);
    this.c = (this.c + t) | 0;
    return (t >>> 0) / 4294967296;
  }

  uniform(lo: number, hi: number): number {
    return lo + this.next() * (hi - lo);
  }

  normal(): number {
    const u = 1 - this.next();
    return Math.sqrt(-2 * Math.log(u)) * Math.cos(2 * Math.PI * this.next());
  }
}

const round = (v: number, digits: number): number => {
  const p = 10 ** digits;
  return Math.round(v * p) / p;
};

/** What makes each device different, derived from the device id so it keeps its character between runs. */
export interface House {
  setpointC: number;
  ratedKW: number;
  flowTargetC: number;
  lossKWPerK: number;
  capacityKWhPerK: number;
  outdoorMeanC: number;
  outdoorSwingC: number;
  phaseSplit: [number, number, number];
  faulty: boolean;
}

export function houseFor(deviceId: string, index: number): House {
  const r = new Rand(deviceId);
  const raw = [r.uniform(0.8, 1.2), r.uniform(0.8, 1.2), r.uniform(0.8, 1.2)];
  const total = raw[0]! + raw[1]! + raw[2]!;
  return {
    setpointC: round(19 + (3 * index) / 4 + r.uniform(-0.2, 0.2), 1),
    ratedKW: round(r.uniform(2, 6), 1),
    flowTargetC: round(r.uniform(35, 55), 1),
    lossKWPerK: r.uniform(0.12, 0.25),
    capacityKWhPerK: r.uniform(2.5, 4.5),
    outdoorMeanC: r.uniform(-1, 6),
    outdoorSwingC: r.uniform(3, 7),
    phaseSplit: [raw[0]! / total, raw[1]! / total, raw[2]! / total],
    faulty: index === FAULT_DEVICE,
  };
}

/** One heating.metrics message. */
export interface Reading {
  flow_temperature_c: number;
  return_temperature_c: number;
  room_temperature_c: number;
  outdoor_temperature_c: number;
  power_kw: number;
  energy_kwh: number;
  heating: boolean;
  phases: { l1: number; l2: number; l3: number };
}

export type Change = "compressor_start" | "compressor_stop" | "";

/** The state of one device's heating, advanced in steps of simulated time. */
export class HeatPump {
  readonly house: House;
  private readonly rnd: Rand;
  private readonly forceFault: boolean;
  time: Date;
  private roomC: number;
  private flowC: number;
  private heating: boolean;
  fault: boolean;
  private energyKWh: number;

  constructor(deviceId: string, index: number, start: Date, forceFault: boolean) {
    this.house = houseFor(deviceId, index);
    this.rnd = new Rand(`${deviceId}-${start.toISOString()}`);
    this.time = start;
    this.forceFault = forceFault && this.house.faulty;
    this.roomC = this.house.setpointC + this.rnd.uniform(-0.6, 0.6);
    this.flowC = this.roomC + 3;
    this.heating = this.roomC < this.house.setpointC;
    this.fault = this.forceFault;
    this.energyKWh = round(this.rnd.uniform(800, 6000), 3);
  }

  /** A slow daily wave: coldest around 05:00 UTC, warmest around 17:00. */
  private outdoorC(at: Date): number {
    const hours = at.getUTCHours() + at.getUTCMinutes() / 60 + at.getUTCSeconds() / 3600;
    return this.house.outdoorMeanC + this.house.outdoorSwingC * Math.sin((2 * Math.PI * (hours - 11)) / 24);
  }

  /** Advances to `at` and returns the reading and whether the compressor started or stopped. */
  step(at: Date): [Reading, Change] {
    const dtS = Math.max(1, (at.getTime() - this.time.getTime()) / 1000);
    const dtH = dtS / 3600;
    this.time = at;
    const house = this.house;
    const outdoor = this.outdoorC(at) + this.rnd.normal() * 0.15;

    if (house.faulty && !this.forceFault) {
      // A fault starts now and then and lasts a while: about 10 % of the time overall.
      if (this.fault && this.rnd.next() < Math.min(1, dtS / 900)) this.fault = false;
      else if (!this.fault && this.rnd.next() < Math.min(1, dtS / 8100)) this.fault = true;
    }
    const wasHeating = this.heating;
    if (this.fault) this.heating = true; // a stuck control keeps the compressor running
    else if (this.roomC < house.setpointC - HYSTERESIS_C) this.heating = true;
    else if (this.roomC > house.setpointC + HYSTERESIS_C) this.heating = false;

    let powerKW: number;
    let returnC: number;
    let heatInKW = 0;
    if (this.heating) {
      // Colder outside: the compressor runs harder.
      const load = 0.6 + 0.4 * Math.min(1, Math.max(0, (15 - outdoor) / 20));
      powerKW = Math.min(6, Math.max(2, house.ratedKW * load * this.rnd.uniform(0.95, 1.05)));
      if (this.fault) {
        // Circulation pump failed: the water overheats and little heat reaches the rooms.
        this.flowC += (78 - this.flowC) * (1 - Math.exp(-dtS / 600));
        returnC = this.roomC + 3 * this.rnd.uniform(0.8, 1.2);
        heatInKW = powerKW * COP * 0.2;
      } else {
        this.flowC += (house.flowTargetC - this.flowC) * (1 - Math.exp(-dtS / 600));
        returnC = this.flowC - (4 + 4 * load) * this.rnd.uniform(0.9, 1.1);
        heatInKW = powerKW * COP;
      }
    } else {
      powerKW = 0.05 * this.rnd.uniform(0.8, 1.2); // controller and circulation pump
      this.flowC += (this.roomC + 2 - this.flowC) * (1 - Math.exp(-dtS / 1800));
      returnC = this.flowC - 1.5 * this.rnd.uniform(0.8, 1.2);
    }
    const lossKW = house.lossKWPerK * (this.roomC - outdoor);
    this.roomC += ((heatInKW - lossKW) * dtH) / house.capacityKWhPerK;

    const powerW = Math.round(powerKW * 1000);
    this.energyKWh = round(this.energyKWh + (powerW / 1000) * dtH, 3);
    const l1 = Math.round(powerW * house.phaseSplit[0]);
    const l2 = Math.round(powerW * house.phaseSplit[1]);
    const reading: Reading = {
      flow_temperature_c: round(this.flowC, 2),
      return_temperature_c: round(Math.max(returnC, this.roomC), 2),
      room_temperature_c: round(this.roomC, 2),
      outdoor_temperature_c: round(outdoor, 2),
      power_kw: powerW / 1000,
      energy_kwh: this.energyKWh,
      heating: this.heating,
      // Whole watts that add up to power_kw exactly.
      phases: { l1, l2, l3: powerW - l1 - l2 },
    };
    let change: Change = "";
    if (this.heating !== wasHeating) change = this.heating ? "compressor_start" : "compressor_stop";
    return [reading, change];
  }
}

/**
 * A UUIDv5 of device, stream and time, like the Python simulator's, so
 * publishing the same history twice stores it once.
 */
export function messageId(deviceId: string, stream: string, at: Date): string {
  const name = `${deviceId}/${stream}/${at.toISOString().slice(0, 19)}+00:00`;
  const b = createHash("sha1").update(ID_NAMESPACE).update(name).digest().subarray(0, 16);
  b[6] = 0x50 | (b[6]! & 0x0f);
  b[8] = 0x80 | (b[8]! & 0x3f);
  const h = b.toString("hex");
  return `${h.slice(0, 8)}-${h.slice(8, 12)}-${h.slice(12, 16)}-${h.slice(16, 20)}-${h.slice(20)}`;
}

interface Settings {
  endpoint: string;
  intervalMs: number;
  fault: boolean;
  backfillHours: number;
  backfillStepMs: number;
}

const wholeSecond = (ms: number) => new Date(Math.floor(ms / 1000) * 1000);
const log = (device: string, message: string, fields: Record<string, unknown> = {}) =>
  console.log(`${new Date().toISOString()} ${device} ${message}${Object.keys(fields).length ? " " + JSON.stringify(fields) : ""}`);

async function backfill(client: MeteorCloud, id: string, pump: HeatPump, until: Date, stepMs: number, seq: { n: number }) {
  const metrics: Message[] = [];
  const events: Message[] = [];
  for (let t = pump.time.getTime() + stepMs; t <= until.getTime(); t += stepMs) {
    const at = new Date(t);
    const [reading, change] = pump.step(at);
    metrics.push({ data: { ...reading }, time: at, seq: seq.n++, id: messageId(id, METRICS_STREAM, at) });
    if (change) events.push({ data: { type: change }, type: change, time: at, id: messageId(id, EVENTS_STREAM, at) });
  }
  // publishMany sends 500 messages per request.
  for (const [streams, name, items] of [
    [client.telemetry, METRICS_STREAM, metrics],
    [client.events, EVENTS_STREAM, events],
  ] as const) {
    if (items.length === 0) continue;
    try {
      const results = await streams.publishMany(name, items);
      const rejected = results.filter((r) => !r.ok).length;
      if (rejected) log(id, "backfill messages rejected", { stream: name, rejected, of: results.length });
    } catch (err) {
      log(id, "backfill not stored", { stream: name, messages: items.length, error: String(err) });
    }
  }
  log(id, "backfilled", { readings: metrics.length, events: events.length });
}

async function runDevice(client: MeteorCloud, id: string, index: number, s: Settings, signal: AbortSignal) {
  const now = wholeSecond(Date.now());
  const start = s.backfillHours > 0 ? new Date(now.getTime() - s.backfillHours * 3600_000) : now;
  const pump = new HeatPump(id, index, start, s.fault);
  const short = id.slice(0, 8);
  log(short, "device ready", { setpoint_c: pump.house.setpointC, heat_pump_kw: pump.house.ratedKW, fault_mode: pump.house.faulty });
  const seq = { n: 0 };
  if (s.backfillHours > 0) await backfill(client, short, pump, now, s.backfillStepMs, seq);
  while (!signal.aborted) {
    await new Promise<void>((r) => {
      const t = setTimeout(r, s.intervalMs);
      signal.addEventListener("abort", () => (clearTimeout(t), r()), { once: true });
    });
    if (signal.aborted) return;
    const at = wholeSecond(Date.now());
    const [reading, change] = pump.step(at);
    try {
      // A publish that fails has already been retried by the SDK; log it and keep simulating.
      await client.telemetry.publish(METRICS_STREAM, reading, { time: at, seq: seq.n, id: messageId(id, METRICS_STREAM, at), signal });
      if (change) {
        await client.events.publish(EVENTS_STREAM, { type: change }, { type: change, time: at, id: messageId(id, EVENTS_STREAM, at), signal });
        log(short, change);
      }
      seq.n++;
      log(short, "reading", { flow_c: reading.flow_temperature_c, room_c: reading.room_temperature_c, power_kw: reading.power_kw, fault: pump.fault });
    } catch (err) {
      if (!signal.aborted) log(short, "reading not stored", { error: String(err) });
    }
  }
}

export async function main(argv: string[]): Promise<number> {
  const { values } = parseArgs({
    args: argv,
    options: {
      devices: { type: "string", default: "0" },
      backfill: { type: "string", default: "0" },
      "backfill-step": { type: "string", default: "60" },
      tokens: { type: "string", default: process.env["TOKENS_DIR"] || "tokens" },
    },
  });
  const interval = Number(process.env["PUBLISH_INTERVAL_SECONDS"] || "10");
  const backfillHours = Number(values.backfill);
  const stepSeconds = Number(values["backfill-step"]);
  const devices = Number(values.devices);
  if (!(interval > 0)) return fail("PUBLISH_INTERVAL_SECONDS must be a positive number");
  if (!(stepSeconds > 0)) return fail("--backfill-step must be a positive number of seconds");
  if (!(backfillHours >= 0 && backfillHours <= 24 * 29)) {
    return fail("--backfill is 0 to 696 hours (the data API refuses readings older than 30 days)");
  }
  const s: Settings = {
    endpoint: process.env["METEORCLOUD_ENDPOINT"] || "http://localhost:8082",
    intervalMs: interval * 1000,
    fault: ["1", "true", "yes"].includes((process.env["FAULT"] ?? "").toLowerCase()),
    backfillHours,
    backfillStepMs: stepSeconds * 1000,
  };
  let files: string[];
  try {
    files = readdirSync(values.tokens).filter((f) => f.endsWith(".token")).sort();
  } catch {
    files = [];
  }
  if (devices > 0) files = files.slice(0, devices);
  if (files.length === 0) return fail(`no token files in ${values.tokens}: run sdk/python/examples/heating-sim/setup.sh first`);

  const stop = new AbortController();
  for (const sig of ["SIGINT", "SIGTERM"] as const) process.once(sig, () => stop.abort());
  const clients: MeteorCloud[] = [];
  const runs = files.map((file, index) => {
    // The token comes from this device's file, even when METEORCLOUD_TOKEN is set.
    const client = new MeteorCloud(
      configFromEnv({ ...process.env, METEORCLOUD_ENDPOINT: s.endpoint, METEORCLOUD_TOKEN: "", METEORCLOUD_TOKEN_FILE: join(values.tokens, file) }),
    );
    clients.push(client);
    return runDevice(client, basename(file, ".token"), index, s, stop.signal);
  });
  console.log(`simulating ${files.length} device(s), publishing to ${s.endpoint} every ${interval} s`);
  await Promise.all(runs);
  await Promise.all(clients.map((c) => c.close()));
  console.log("stopped");
  return 0;
}

function fail(message: string): number {
  console.error(message);
  return 2;
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  process.exitCode = await main(process.argv.slice(2));
}
