// The client's shared state. Internal.
#pragma once

#include <atomic>
#include <memory>
#include <mutex>

#include "meteorcloud/client.hpp"
#include "meteorcloud/commands.hpp"
#include "live.hpp"
#include "token.hpp"
#include "transport.hpp"

namespace meteorcloud::detail {

/** How long close() lets running command handlers finish. */
inline constexpr std::chrono::milliseconds kDrainTimeout{10000};

struct ClientImpl {
  ClientImpl(Config c, Logger l);
  ~ClientImpl() { close(); }
  ClientImpl(const ClientImpl&) = delete;
  ClientImpl& operator=(const ClientImpl&) = delete;

  void check_open() const {
    if (closed.load()) throw ClosedError("closed", "The client is closed");
  }

  Config config;
  Logger log;
  TokenSource tokens;
  Transport http;
  Streams telemetry;
  Streams events;
  Streams inference;
  Commands commands;
  std::shared_ptr<Live> live;
  std::atomic<bool> closing{false};
  std::atomic<bool> closed{false};
  std::mutex close_mu;
  bool close_done = false;

  /**
   * Drains the handlers and closes the transport; a second caller waits for the
   * first. From a handler's own thread it only asks for the close (stops taking
   * commands and wakes run()), because waiting there would wait for itself.
   */
  void close();
};

/** Whether this thread runs command handlers. */
bool on_handler_thread();
std::string utf8_prefix(const std::string& s, std::size_t n);

/** Throws ValidationError unless data is a JSON object without NaN or infinite numbers. */
void check_data(const Json& data);

}  // namespace meteorcloud::detail
