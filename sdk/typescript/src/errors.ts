/**
 * Errors thrown by the MeteorCloud SDK. Every error is a {@link MeteorCloudError};
 * test the class with `instanceof`. Errors that came from the service carry its
 * machine-readable `code` (for example `forbidden_stream`) and the HTTP `status`.
 */
import type { Command } from "./models.js";

export interface ErrorOptions {
  code?: string;
  status?: number;
  cause?: unknown;
}

export class MeteorCloudError extends Error {
  readonly code: string;
  /** HTTP status, undefined when the error did not come from a response. */
  readonly status: number | undefined;

  constructor(message: string, options: ErrorOptions = {}) {
    super(message, options.cause === undefined ? undefined : { cause: options.cause });
    this.name = new.target.name;
    this.code = options.code ?? "";
    this.status = options.status;
  }

  override toString(): string {
    return this.code ? `${this.name}: ${this.message} [${this.code}]` : `${this.name}: ${this.message}`;
  }
}

/** The endpoint or token is missing, malformed or unreadable. */
export class ConfigurationError extends MeteorCloudError {}
/** The token is missing, invalid, expired or revoked. */
export class AuthenticationError extends MeteorCloudError {}
/** The application may not do this (stream or command permission). */
export class PermissionDeniedError extends MeteorCloudError {}
/** The request was refused as invalid; repeating it unchanged will not help. */
export class ValidationError extends MeteorCloudError {}
/** The item does not exist or is not visible to this application. */
export class NotFoundError extends MeteorCloudError {}
/** Too many requests for this credential, and the retry time ran out. */
export class RateLimitedError extends MeteorCloudError {}
/**
 * MeteorCloud could not be reached or is overloaded, and the retry time ran out.
 * Nothing from a failed publish may be assumed stored; publishing again with the
 * same message ids is safe.
 */
export class UnavailableError extends MeteorCloudError {}
/** The service rejected a message (`code` says why). */
export class PublishError extends MeteorCloudError {}
/** The client or subscription is closed. */
export class ClosedError extends MeteorCloudError {}

/** Maps an HTTP error answer to an SDK error. */
export function errorFromResponse(status: number, code: string, message: string): MeteorCloudError {
  const text = message || `MeteorCloud answered HTTP ${status}`;
  const options = { code, status };
  if (status === 401) return new AuthenticationError(text, options);
  if (status === 403) return new PermissionDeniedError(text, options);
  if (status === 404) return new NotFoundError(text, options);
  if (status === 429) return new RateLimitedError(text, options);
  if (status >= 500) return new UnavailableError(text, options);
  return new ValidationError(text, options);
}

/** A command ended in a state other than SUCCEEDED (`code` is that state in lower case). */
export class CommandError extends MeteorCloudError {
  /** The command as last seen. */
  readonly command: Command | undefined;
  constructor(message: string, options: ErrorOptions & { command?: Command } = {}) {
    super(message, options);
    this.command = options.command;
  }
}

/** Waiting for a command took longer than allowed. It is also a CommandError. */
export class CommandTimeoutError extends CommandError {}
