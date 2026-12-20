import { closeSync, fstatSync, openSync, readFileSync, type Stats } from "node:fs";
import { ConfigurationError } from "./errors.js";

/**
 * Supplies the current token. With a token file, the file is read again whenever
 * it changes, so a rotated credential is picked up without a restart. While the
 * file is missing or empty (a rotation may be replacing it), the last token keeps
 * being used.
 */
export class TokenSource {
  private cached = "";
  private mtimeMs = -1;
  private size = -1;
  private ino = -1;
  private seen = "";
  private loadedAt = 0;

  private readonly token: string;
  private readonly path: string;

  constructor(token: string, path: string) {
    this.token = token;
    this.path = path;
  }

  /** The current token. Throws ConfigurationError when there is none. */
  get(): string {
    return this.read(false);
  }

  /** Reads the file again and reports whether the token changed. */
  refresh(): boolean {
    if (this.path === "") return false;
    const before = this.cached;
    try {
      return this.read(true) !== before;
    } catch {
      return false;
    }
  }

  /** Whether the token was loaded or changed within the last `ms` milliseconds. */
  fresh(ms: number): boolean {
    return this.loadedAt !== 0 && Date.now() - this.loadedAt < ms;
  }

  private read(force: boolean): string {
    if (this.path === "") {
      this.note(this.token);
      return this.token;
    }
    try {
      // stat and read the same open file, so a rotation between the two cannot mix them up.
      const fd = openSync(this.path, "r");
      let info: Stats;
      let token: string | undefined;
      try {
        info = fstatSync(fd);
        if (force || this.cached === "" || info.mtimeMs !== this.mtimeMs || info.size !== this.size || info.ino !== this.ino) {
          token = readFileSync(fd, "utf8").trim();
        }
      } finally {
        closeSync(fd);
      }
      if (token !== undefined) {
        if (token === "") {
          if (this.cached !== "") return this.cached;
          throw new ConfigurationError(`Token file ${this.path} is empty`, { code: "no_credentials" });
        }
        this.cached = token;
        this.mtimeMs = info.mtimeMs;
        this.size = info.size;
        this.ino = info.ino;
      }
    } catch (err) {
      if (err instanceof ConfigurationError) throw err;
      if (this.cached !== "") return this.cached;
      throw new ConfigurationError(`Cannot read the token file ${this.path}: ${(err as Error).message}`, {
        code: "no_credentials",
        cause: err,
      });
    }
    this.note(this.cached);
    return this.cached;
  }

  private note(token: string): void {
    if (token !== this.seen) {
      this.seen = token;
      this.loadedAt = Date.now();
    }
  }
}
