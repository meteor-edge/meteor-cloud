// Live data and commands with the TypeScript SDK: watches heating.metrics of
// every device live and answers set_setpoint commands.
//
//   npm run build
//   METEORCLOUD_ENDPOINT=http://localhost:8082 METEORCLOUD_TOKEN_FILE=./token node examples/thermostat/thermostat.ts
//
// The application needs subscribe on heating.** and receive_commands. Send it a
// command from another application with
//
//   await client.commands.call("thermostat", "set_setpoint", { setpoint_c: 21 });
import { pathToFileURL } from "node:url";
import { MeteorCloud, type Command } from "@meteorcloud/sdk";

export class Thermostat {
  setpointC = 20;

  /** A command can arrive twice, so it sets a value instead of adding to it. */
  setSetpoint(cmd: Command): { setpoint_c: number } {
    const v = cmd.payload["setpoint_c"];
    if (typeof v !== "number" || v < 5 || v > 30) throw new Error("setpoint_c must be a number from 5 to 30");
    this.setpointC = v;
    console.log(`setpoint changed to ${v} by ${cmd.issuedBy}`);
    return { setpoint_c: v };
  }

  /** A warning when a room is more than 1 °C below the setpoint. */
  check(deviceId: string | null, roomC: unknown): string | undefined {
    if (typeof roomC === "number" && roomC < this.setpointC - 1) {
      return `room too cold on ${deviceId}: ${roomC} °C, setpoint ${this.setpointC} °C`;
    }
    return undefined;
  }
}

export async function main(): Promise<void> {
  const client = MeteorCloud.fromEnv();
  const thermostat = new Thermostat();
  client.commands.handle("set_setpoint", (cmd) => thermostat.setSetpoint(cmd));

  const sub = await client.telemetry.subscribe("heating.metrics");
  void (async () => {
    try {
      for await (const ev of sub) {
        const warning = thermostat.check(ev.deviceId, ev.data["room_temperature_c"]);
        if (warning) console.warn(warning);
      }
    } catch (err) {
      console.error("subscription ended:", err);
    }
  })();
  await client.run(); // handles commands until Ctrl+C, then closes
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  await main();
}
