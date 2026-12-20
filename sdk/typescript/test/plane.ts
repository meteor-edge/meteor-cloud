// Runs the real MeteorCloud data plane (in-memory storage and bus) for the
// integration tests, with a policy file the test controls. The binary comes from
// METEORCLOUD_DATAPLANE_BIN, or is built once from src/data-plane/go.
// Tests skip when METEORCLOUD_SKIP_INTEGRATION is set.
import { execFileSync, spawn, type ChildProcess } from "node:child_process";
import { createHash } from "node:crypto";
import { existsSync, mkdtempSync, openSync, readFileSync, renameSync, writeFileSync } from "node:fs";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

export const ORG = "11111111-1111-1111-1111-111111111111";
export const skipIntegration = process.env["METEORCLOUD_SKIP_INTEGRATION"] !== undefined;

export interface Permissions {
  publish?: string[];
  subscribe?: string[];
  read?: string[];
  receive_commands?: boolean;
  send_commands?: string[];
}

let built: string | undefined;

function binary(): string {
  const fromEnv = process.env["METEORCLOUD_DATAPLANE_BIN"];
  if (fromEnv) return fromEnv;
  if (built) return built;
  const here = dirname(fileURLToPath(import.meta.url));
  const src = join(here, "..", "..", "..", "src", "data-plane", "go");
  const out = join(mkdtempSync(join(tmpdir(), "meteorcloud-dataplane-")), "dataplane");
  execFileSync("go", ["build", "-o", out, "./cmd/dataplane"], { cwd: src, stdio: "inherit" });
  built = out;
  return out;
}

function freePort(): Promise<number> {
  return new Promise((resolve, reject) => {
    const s = createServer();
    s.listen(0, "127.0.0.1", () => {
      const port = (s.address() as { port: number }).port;
      s.close(() => resolve(port));
    });
    s.on("error", reject);
  });
}

export class Plane {
  endpoint = "";
  readonly dir = mkdtempSync(join(tmpdir(), "meteorcloud-plane-"));
  private readonly apps = new Map<string, Record<string, unknown>>();
  private creds: Array<Record<string, unknown>> = [];
  private n = 0;
  private proc: ChildProcess | undefined;

  static async start(): Promise<Plane> {
    const p = new Plane();
    p.write();
    const [port, ops] = [await freePort(), await freePort()];
    p.endpoint = `http://127.0.0.1:${port}`;
    const log = openSync(join(p.dir, "dataplane.log"), "w");
    p.proc = spawn(binary(), [], {
      env: {
        PATH: process.env["PATH"] ?? "",
        DATAPLANE_HTTP_ADDR: `127.0.0.1:${port}`,
        DATAPLANE_OPS_ADDR: `127.0.0.1:${ops}`,
        DATAPLANE_STORAGE: "memory",
        DATAPLANE_BUS: "memory",
        DATAPLANE_POLICY_FILE: join(p.dir, "policy.json"),
        DATAPLANE_POLICY_INTERVAL: "150ms",
        DATAPLANE_COMMAND_ACK_TIMEOUT: "400ms",
        DATAPLANE_LIFECYCLE_EVENTS: "false",
        LOG_LEVEL: "warn",
      },
      stdio: ["ignore", log, log],
    });
    const deadline = Date.now() + 15000;
    for (;;) {
      try {
        const res = await fetch(`${p.endpoint}/healthz`);
        if (res.status === 200) break;
      } catch {
        // not up yet
      }
      if (Date.now() > deadline) throw new Error("data plane did not start: " + p.log());
      await new Promise((r) => setTimeout(r, 50));
    }
    return p;
  }

  log(): string {
    const path = join(this.dir, "dataplane.log");
    return existsSync(path) ? readFileSync(path, "utf8") : "";
  }

  async stop(): Promise<void> {
    const proc = this.proc;
    if (!proc || proc.exitCode !== null) return;
    await new Promise<void>((resolve) => {
      const t = setTimeout(() => proc.kill("SIGKILL"), 5000);
      proc.on("exit", () => {
        clearTimeout(t);
        resolve();
      });
      proc.kill("SIGINT");
    });
  }

  /** Adds an application to the policy. */
  async addApp(slug: string, perms: Permissions): Promise<void> {
    this.n++;
    this.apps.set(slug, {
      id: `aaaaaaaa-0000-0000-0000-${String(this.n).padStart(12, "0")}`,
      organization_id: ORG,
      slug,
      permissions: { publish: [], subscribe: [], read: [], receive_commands: false, send_commands: [], ...perms },
    });
    await this.apply();
  }

  /** Issues a credential for the application, optionally for one device. */
  async token(slug: string, deviceId?: string): Promise<string> {
    this.n++;
    const token = `mca_test_${slug}_${this.n}`;
    this.creds.push({
      id: `cccccccc-0000-0000-0000-${String(this.n).padStart(12, "0")}`,
      organization_id: ORG,
      application_id: this.apps.get(slug)?.["id"],
      device_id: deviceId ?? null,
      environment: "test",
      token_hash: createHash("sha256").update(token).digest("hex"),
      expires_at: new Date(Date.now() + 3600_000).toISOString(),
    });
    await this.apply();
    return token;
  }

  /** Removes the credential of token. */
  async revoke(token: string): Promise<void> {
    const hash = createHash("sha256").update(token).digest("hex");
    this.creds = this.creds.filter((c) => c["token_hash"] !== hash);
    await this.apply();
  }

  private write(): void {
    const path = join(this.dir, "policy.json");
    writeFileSync(
      path + ".tmp",
      JSON.stringify({ generated_at: new Date().toISOString(), applications: [...this.apps.values()], credentials: this.creds }),
      { mode: 0o600 },
    );
    renameSync(path + ".tmp", path);
  }

  /** Writes the policy and waits until the data plane has read it. */
  private async apply(): Promise<void> {
    this.write();
    if (this.proc) await new Promise((r) => setTimeout(r, 450));
  }
}
