// Live subscriptions: events as they are stored.
#pragma once

#include <chrono>
#include <exception>
#include <memory>
#include <optional>
#include <string>

#include "meteorcloud/models.hpp"

namespace meteorcloud {

struct SubscribeOptions {
  /** Only events from this device. */
  std::string device_id;
  /** Only events from this application. */
  std::string application;
};

namespace detail {
class Live;
struct SubState;
}  // namespace detail

/**
 * Events of one stream pattern as they are stored, from streams.subscribe().
 * A full buffer (config.subscription_buffer) makes the SDK stop reading the
 * connection, so the SDK drops no event; while it is full the other
 * subscriptions and commands of the client wait too, so read every
 * subscription promptly. A reader that stays too slow is disconnected by
 * MeteorCloud (close 4008) and the SDK reconnects. Safe to use from several
 * threads; destroying it closes it.
 */
class Subscription {
 public:
  Subscription(Subscription&&) noexcept;
  Subscription& operator=(Subscription&&) noexcept;
  Subscription(const Subscription&) = delete;
  Subscription& operator=(const Subscription&) = delete;
  ~Subscription();

  const std::string& id() const;
  const std::string& stream() const;

  /**
   * The next event, waiting at most timeout (none: until one arrives). Returns
   * nullopt when the time ran out. Buffered events are returned even after the
   * subscription ended; then it throws the refusal (PermissionDeniedError or
   * ValidationError when MeteorCloud refused it after a reconnect) or ClosedError.
   */
  std::optional<Event> next(std::optional<std::chrono::milliseconds> timeout = std::nullopt);

  /** Ends the subscription. */
  void close();
  /** Whether it ended. */
  bool closed() const;
  /** Why it ended: null while it runs or after close. */
  std::exception_ptr error() const;

 private:
  friend class detail::Live;
  Subscription(std::shared_ptr<detail::Live> live, std::shared_ptr<detail::SubState> state);
  std::shared_ptr<detail::Live> live_;
  std::shared_ptr<detail::SubState> state_;
};

}  // namespace meteorcloud
