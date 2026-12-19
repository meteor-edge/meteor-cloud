/** One stored message, as query and subscribe return it. */
export interface Event<T = Record<string, unknown>> {
  id: string;
  schemaVersion: number;
  kind: string;
  type: string;
  stream: string;
  organizationId: string;
  applicationId: string;
  application: string;
  deviceId: string | null;
  environment: string | null;
  time: Date;
  receivedAt: Date | null;
  seq: number | null;
  data: T;
}

/** A message to publish. Only `data` is required. */
export interface Message<T = Record<string, unknown>> {
  /** A JSON object. */
  data: T;
  /** Unique id; publishing the same id twice stores it once. Default: a new UUIDv7. */
  id?: string;
  /** When it was measured. Default: when MeteorCloud receives it. */
  time?: Date | string;
  /** Sequence number from the publisher. */
  seq?: number;
  /** Event type, for kind "event". */
  type?: string;
}

/** What happened to one published message. */
export interface PublishResult {
  id: string;
  /** stored, accepted (queued for storage), duplicate (already stored) or rejected. */
  status: string;
  /** True for every status except rejected. */
  ok: boolean;
  errorCode: string | null;
  errorMessage: string | null;
}

export interface Page {
  events: Event[];
  /** Pass as `cursor` for the next page; null on the last page. */
  nextCursor: string | null;
}

export interface Bucket {
  start: Date;
  /** null when the bucket has no value for the field. */
  value: number | null;
  count: number;
}

export interface Permissions {
  publish: string[];
  subscribe: string[];
  read: string[];
  receiveCommands: boolean;
  sendCommands: string[];
}

/** Who the token acts as. */
export interface Identity {
  organizationId: string;
  applicationId: string;
  application: string;
  environment: string | null;
  deviceId: string | null;
  credentialId: string;
  expiresAt: Date | null;
  permissions: Permissions;
}

type Raw = Record<string, unknown>;

const str = (v: unknown): string => (typeof v === "string" ? v : "");
const strOrNull = (v: unknown): string | null => (typeof v === "string" && v !== "" ? v : null);
const date = (v: unknown): Date | null => (typeof v === "string" && v !== "" ? new Date(v) : null);
const list = (v: unknown): string[] => (Array.isArray(v) ? v.filter((x): x is string => typeof x === "string") : []);

export function eventFromWire(raw: Raw): Event {
  return {
    id: str(raw["id"]),
    schemaVersion: typeof raw["schema_version"] === "number" ? raw["schema_version"] : 1,
    kind: str(raw["kind"]),
    type: str(raw["type"]),
    stream: str(raw["stream"]),
    organizationId: str(raw["organization_id"]),
    applicationId: str(raw["application_id"]),
    application: str(raw["application"]),
    deviceId: strOrNull(raw["device_id"]),
    environment: strOrNull(raw["environment"]),
    time: date(raw["time"]) ?? new Date(0),
    receivedAt: date(raw["received_at"]),
    seq: typeof raw["seq"] === "number" ? raw["seq"] : null,
    data: raw["data"] && typeof raw["data"] === "object" ? (raw["data"] as Record<string, unknown>) : {},
  };
}

export function identityFromWire(raw: Raw): Identity {
  const p = (raw["permissions"] ?? {}) as Raw;
  return {
    organizationId: str(raw["organization_id"]),
    applicationId: str(raw["application_id"]),
    application: str(raw["application"]),
    environment: strOrNull(raw["environment"]),
    deviceId: strOrNull(raw["device_id"]),
    credentialId: str(raw["credential_id"]),
    expiresAt: date(raw["expires_at"]),
    permissions: {
      publish: list(p["publish"]),
      subscribe: list(p["subscribe"]),
      read: list(p["read"]),
      receiveCommands: p["receive_commands"] === true,
      sendCommands: list(p["send_commands"]),
    },
  };
}
