#pragma once

#include <chrono>
#include <cstdint>
#include <optional>
#include <string>
#include <vector>

#include <nlohmann/json.hpp>

namespace meteorcloud {

using Json = nlohmann::json;
using Time = std::chrono::system_clock::time_point;

/** RFC 3339 in UTC with milliseconds, e.g. 2026-12-19T10:00:00.000Z. */
std::string format_time(Time t);
/** Parses RFC 3339 with an optional fraction and Z or an offset. Throws ValidationError. */
Time parse_time(const std::string& s);

/** One stored message, as query and subscribe return it. */
struct Event {
  std::string id;
  int schema_version = 1;
  std::string kind;
  std::string type;
  std::string stream;
  std::string organization_id;
  std::string application_id;
  std::string application;
  std::string device_id;    // empty when not from a device
  std::string environment;  // empty when unknown
  Time time{};
  std::optional<Time> received_at;
  std::optional<std::int64_t> seq;
  Json data = Json::object();

  static Event from_json(const Json& j);
};

/** The optional fields of a message to publish. */
struct PublishOptions {
  /** Unique id; publishing the same id twice stores it once. Empty: a new UUIDv7. */
  std::string id;
  /** When it was measured. Unset: when MeteorCloud receives it. */
  std::optional<Time> time;
  std::optional<std::int64_t> seq;
  /** Event type, for kind "event". */
  std::string type;
};

/** A message to publish with publish_many. Only data is required; it must be a JSON object. */
struct Message : PublishOptions {
  Json data = Json::object();
};

/** What happened to one published message. */
struct PublishResult {
  std::string id;
  /** stored, accepted (queued for storage), duplicate (already stored) or rejected. */
  std::string status;
  std::string error_code;
  std::string error_message;
  /** True for every status except rejected. */
  bool ok() const { return status == "stored" || status == "accepted" || status == "duplicate"; }
};

struct Page {
  std::vector<Event> events;
  /** Pass as cursor for the next page; empty on the last page. */
  std::string next_cursor;
};

struct Bucket {
  Time start{};
  /** Unset when the bucket has no value for the field. */
  std::optional<double> value;
  std::int64_t count = 0;
};

struct Permissions {
  std::vector<std::string> publish, subscribe, read, send_commands;
  bool receive_commands = false;
};

/** Who the token acts as. */
struct Identity {
  std::string organization_id;
  std::string application_id;
  std::string application;
  std::string environment;
  std::string device_id;
  std::string credential_id;
  std::optional<Time> expires_at;
  Permissions permissions;

  static Identity from_json(const Json& j);
};

/** A command as MeteorCloud reports it. States: PENDING, DISPATCHED, RECEIVED, EXECUTING, SUCCEEDED, FAILED, TIMEOUT. */
struct Command {
  std::string id;
  std::string organization_id;
  std::string application_id;
  /** The target application. */
  std::string application;
  std::string device_id;  // empty when not for one device
  std::string name;
  Json payload = Json::object();
  std::string state;
  std::string issued_by;
  std::string idempotency_key;
  int attempts = 0;
  int max_attempts = 0;
  int timeout_seconds = 0;
  std::optional<Time> created_at, updated_at, expires_at, completed_at;
  /** Set once it SUCCEEDED with a result. */
  std::optional<Json> result;
  /** Why it FAILED. */
  std::string error;

  /** Whether it reached a final state: SUCCEEDED, FAILED or TIMEOUT. */
  bool done() const { return state == "SUCCEEDED" || state == "FAILED" || state == "TIMEOUT"; }
  static Command from_json(const Json& j);
};

}  // namespace meteorcloud
