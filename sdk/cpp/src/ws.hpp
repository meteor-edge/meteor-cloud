// A small RFC 6455 client: what the live connection needs (text messages, ping,
// pong, close). It runs over a libcurl connection in connect-only mode, so TLS,
// METEORCLOUD_CA_FILE and proxies work as for every other request. Internal.
#pragma once

#include <atomic>
#include <chrono>
#include <cstdint>
#include <memory>
#include <stdexcept>
#include <string>

#include "meteorcloud/config.hpp"

namespace meteorcloud::detail {

/** The server answered the upgrade with this HTTP status instead of 101. */
class HandshakeError : public std::runtime_error {
 public:
  HandshakeError(int status, const std::string& message) : std::runtime_error(message), status_(status) {}
  int status() const noexcept { return status_; }

 private:
  int status_;
};

class WsConnection {
 public:
  /** Opens the connection and upgrades it. Throws HandshakeError, or std::runtime_error when unreachable. */
  /** stop ends a dial in progress (connect and upgrade) as soon as it turns true; wake_fd wakes the upgrade wait. */
  static std::unique_ptr<WsConnection> dial(const Config& config, const std::string& path, const std::string& token,
                                            const std::string& user_agent, const std::atomic<bool>* stop = nullptr,
                                            int wake_fd = -1);
  ~WsConnection();
  WsConnection(const WsConnection&) = delete;
  WsConnection& operator=(const WsConnection&) = delete;

  enum class Result { Message, Again, Closed };
  /**
   * Reads what has arrived and returns the next whole text message in msg, or
   * Again when there is none yet, or Closed (see close_code). Answers pings and
   * notes pongs itself. Call from one thread only, the same that sends.
   */
  Result read(std::string& msg);
  /** Waits up to d for data to read (returns at once when a whole frame is already buffered); true when there may be some. */
  bool wait_readable(std::chrono::milliseconds d, int extra_fd = -1);

  void send_text(const std::string& text);
  void send_ping();
  /** Sends a close frame (best effort). */
  void close(int code, const std::string& reason);

  /** 1006 when the connection ended without a close frame. */
  int close_code() const { return close_code_; }
  const std::string& close_reason() const { return close_reason_; }
  /** Whether a pong arrived since the last call, which clears it. */
  bool take_pong() {
    bool p = pong_;
    pong_ = false;
    return p;
  }

  static constexpr std::size_t kMaxMessageBytes = 4u << 20;

 private:
  WsConnection() = default;
  void frame(std::uint8_t opcode, const std::string& payload);
  void write_all(const char* data, std::size_t n);
  bool fill();  // reads more bytes into rbuf_; false on end of stream
  bool frame_buffered() const;  // rbuf_ holds at least one whole frame

  void* curl_ = nullptr;
  long fd_ = -1;
  std::string rbuf_;
  std::string message_;  // fragments of the message being read
  bool in_message_ = false;
  bool closed_ = false;
  bool close_sent_ = false;
  bool pong_ = false;
  int close_code_ = 1006;
  std::string close_reason_;
};

/** Base64 of data. */
std::string base64(const std::string& data);
/** SHA-1 digest (20 bytes) of data. */
std::string sha1(const std::string& data);

}  // namespace meteorcloud::detail
