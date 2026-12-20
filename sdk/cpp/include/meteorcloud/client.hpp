#pragma once

#include <cstddef>
#include <functional>
#include <map>
#include <memory>
#include <optional>
#include <string>
#include <vector>

#include "meteorcloud/commands.hpp"
#include "meteorcloud/config.hpp"
#include "meteorcloud/errors.hpp"
#include "meteorcloud/live.hpp"
#include "meteorcloud/models.hpp"

namespace meteorcloud {

/** Version of the SDK, sent in the User-Agent. */
const char* version();

/** Most messages in one publish request; publish_many splits longer lists. */
inline constexpr std::size_t kMaxBatch = 500;

enum class LogLevel { Debug, Info, Warn, Error };
/** Where the SDK reports retries, reconnects and handler failures. Default: warnings and errors to stderr. */
using Logger = std::function<void(LogLevel, const std::string&)>;
/** A logger that drops everything. */
Logger silent_logger();

struct Filters {
  std::optional<Time> start;
  std::optional<Time> end;
  std::string device_id;
  std::string application;
  /** Equality filters on data fields, e.g. {{"heating", true}}. */
  Json where = Json::object();
};

struct QueryOptions : Filters {
  /** Events per page (default 100, at most 1000). */
  int limit = 100;
  /** "asc" (default) or "desc". */
  std::string order = "asc";
  std::string cursor;
};

struct AggregateOptions : Filters {
  /** Numeric data field; not needed for count. */
  std::string field;
  /** avg (default), min, max, sum or count. */
  std::string function = "avg";
  /** Bucket width such as 1m (default), 5m, 1h, 1d. */
  std::string bucket = "1m";
};

namespace detail {
struct ClientImpl;
}

/**
 * The data of one kind (telemetry, event or inference): client.telemetry(),
 * client.events(), client.inference(). Safe to use from several threads.
 */
class Streams {
 public:
  const std::string& kind() const { return kind_; }

  /**
   * Publishes one message (data is a JSON object) and returns once MeteorCloud
   * stored or accepted it. The id is chosen before the first try, so a retry
   * never stores it twice. Throws PublishError when the message is rejected.
   */
  PublishResult publish(const std::string& stream, const Json& data, const PublishOptions& options = {});
  /** Publishes many messages, kMaxBatch per request; one result per message in order. A rejected message does not throw: check ok(). */
  std::vector<PublishResult> publish_many(const std::string& stream, const std::vector<Message>& messages);

  /** One page of stored events. Pass next_cursor as cursor for the next one. */
  Page query(const std::string& stream, const QueryOptions& options = {});
  /** Calls fn for every matching event, page by page (options.limit per request), until fn returns false or max_events were read (0: all). */
  void query_all(const std::string& stream, const std::function<bool(const Event&)>& fn, QueryOptions options = {},
                 std::size_t max_events = 0);
  /** Aggregates a field over time buckets. Empty buckets are left out. */
  std::vector<Bucket> aggregate(const std::string& stream, const AggregateOptions& options = {});

  /**
   * Receives messages as they are stored. stream may be a pattern: "*" matches
   * one name segment and a trailing "**" one or more ("energy.*", "alerts.**").
   * Returns once MeteorCloud confirms the subscription; a refusal throws
   * PermissionDeniedError or ValidationError, and a refused connection
   * AuthenticationError. If MeteorCloud cannot be reached within config.timeout
   * the subscription is returned anyway and becomes active once it is.
   */
  Subscription subscribe(const std::string& stream, const SubscribeOptions& options = {});

 private:
  friend struct detail::ClientImpl;
  Streams(detail::ClientImpl* impl, std::string kind) : impl_(impl), kind_(std::move(kind)) {}
  std::vector<PublishResult> send(const std::vector<Json>& wire);
  Json wire(const std::string& stream, const Message& m) const;
  std::map<std::string, std::string> filters(const Filters& f) const;

  detail::ClientImpl* impl_;
  std::string kind_;
};

/**
 * A MeteorCloud client. Create one per process and reuse it; it is safe to use
 * from several threads.
 *
 *   auto client = meteorcloud::Client::from_env();
 *   client.telemetry().publish("energy.meter", {{"power_w", 230}});
 */
class Client {
 public:
  explicit Client(Config config, Logger logger = nullptr);
  /** A client from the METEORCLOUD_* variables. */
  static Client from_env(Logger logger = nullptr);
  ~Client();
  Client(Client&&) noexcept;
  Client& operator=(Client&&) noexcept;
  Client(const Client&) = delete;
  Client& operator=(const Client&) = delete;

  const Config& config() const;
  Streams& telemetry();
  Streams& events();
  Streams& inference();

  /** Sends commands and handles the ones sent to this application. */
  Commands& commands();

  /** Who the token acts as, with its permissions. */
  Identity whoami();

  /** Opens the live connection and takes commands for the registered handlers, in the background. Returns at once. */
  void start();
  /** Whether the live connection is up. */
  bool connected() const;
  /**
   * Starts taking commands and blocks until close() is called from another
   * thread or, with handle_signals, until SIGINT or SIGTERM; then closes the client.
   */
  void run(bool handle_signals = true);

  /**
   * Stops taking commands, gives running handlers 10 s to finish (they can still
   * use the client), then closes connections: a call waiting to retry ends with
   * ClosedError. Blocks until the handlers have returned; a second caller waits
   * for the first. Called from a command handler it only asks for the close
   * (run() then returns, or the destructor finishes it). Calls after close throw
   * ClosedError.
   */
  void close();

  /** @internal */
  detail::ClientImpl& impl() { return *impl_; }

 private:
  std::unique_ptr<detail::ClientImpl> impl_;
};

}  // namespace meteorcloud
