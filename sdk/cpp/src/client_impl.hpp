// The client's shared state. Internal.
#pragma once

#include <atomic>
#include <memory>

#include "meteorcloud/client.hpp"
#include "token.hpp"
#include "transport.hpp"

namespace meteorcloud::detail {

struct ClientImpl {
  ClientImpl(Config c, Logger l);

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
  std::atomic<bool> closed{false};
};

/** Throws ValidationError unless data is a JSON object without NaN or infinite numbers. */
void check_data(const Json& data);

}  // namespace meteorcloud::detail
