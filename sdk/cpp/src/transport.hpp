#pragma once

#include <atomic>
#include <chrono>
#include <condition_variable>
#include <functional>
#include <mutex>
#include <optional>
#include <string>
#include <utility>
#include <vector>

#include "meteorcloud/client.hpp"
#include "meteorcloud/config.hpp"
#include "meteorcloud/models.hpp"
#include "token.hpp"

namespace meteorcloud::detail {

using Query = std::vector<std::pair<std::string, std::string>>;

std::string user_agent();

/**
 * Sends requests with the token, retries what is safe to retry and maps error
 * answers to SDK errors. Thread safe: each call uses its own curl handle from a
 * small pool, so connections are reused.
 */
class Transport {
 public:
  Transport(const Config& config, TokenSource& tokens, Logger log);
  ~Transport();
  Transport(const Transport&) = delete;
  Transport& operator=(const Transport&) = delete;

  /**
   * Sends one call, retrying network errors, 429, 502, 503 and 504 with full
   * jitter (honouring Retry-After, at most 30 s) until the retry time runs out.
   * Every call the SDK makes is idempotent. Returns the decoded JSON answer
   * (null for an empty one). Throws the SDK error of the last attempt.
   */
  Json request(const std::string& method, const std::string& path, const Query& query = {},
               const std::optional<Json>& body = std::nullopt);

  /** Ends waits between retries and requests in flight with ClosedError. */
  void close();
  bool closed() const { return closed_.load(); }

  /** Waits d unless closed first; returns false when closed. */
  bool wait(std::chrono::milliseconds d);

  /** Tests replace these: the pause between attempts, and the clock for the retry deadline. */
  std::function<void(std::chrono::milliseconds)> sleep_hook;
  std::function<std::chrono::steady_clock::time_point()> now = [] { return std::chrono::steady_clock::now(); };

  const Config& config() const { return config_; }
  TokenSource& tokens() { return tokens_; }
  const Logger& log() const { return log_; }

 private:
  struct Attempt;
  Attempt once(const std::string& method, const std::string& url, const std::string* payload);
  void* take_handle();
  void give_handle(void* h);

  const Config& config_;
  TokenSource& tokens_;
  Logger log_;
  std::atomic<bool> closed_{false};
  std::mutex mu_;
  std::condition_variable cv_;
  std::vector<void*> pool_;
};

}  // namespace meteorcloud::detail
