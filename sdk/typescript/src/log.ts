/** Where the SDK reports retries, reconnects and handler failures. */
export interface Logger {
  debug(message: string, fields?: Record<string, unknown>): void;
  info(message: string, fields?: Record<string, unknown>): void;
  warn(message: string, fields?: Record<string, unknown>): void;
  error(message: string, fields?: Record<string, unknown>): void;
}

function write(level: string, message: string, fields?: Record<string, unknown>): void {
  const extra = fields && Object.keys(fields).length > 0 ? " " + JSON.stringify(fields) : "";
  process.stderr.write(`meteorcloud ${level}: ${message}${extra}\n`);
}

/** The default: warnings and errors to stderr. */
export const stderrLogger: Logger = {
  debug() {},
  info() {},
  warn: (m, f) => write("warn", m, f),
  error: (m, f) => write("error", m, f),
};

/** A logger that drops everything. */
export const silentLogger: Logger = { debug() {}, info() {}, warn() {}, error() {} };
