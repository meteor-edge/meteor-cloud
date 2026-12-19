#pragma once

#include <chrono>
#include <mutex>
#include <string>

namespace meteorcloud::detail {

/**
 * Supplies the current token. With a token file, the file is read again
 * whenever it changes, so a rotated credential is picked up without a restart.
 * While the file is missing or empty (a rotation may be replacing it), the last
 * token keeps being used.
 */
class TokenSource {
 public:
  TokenSource(std::string token, std::string path) : static_(std::move(token)), path_(std::move(path)) {}
  /** The current token. Throws ConfigurationError when there is none. */
  std::string get();
  /** Reads the file again and reports whether the token changed. */
  bool refresh();
  /** Whether the token was loaded or changed within d. */
  bool fresh(std::chrono::milliseconds d);

 private:
  std::string read_locked(bool force);
  void note(const std::string& token);

  std::string static_;
  std::string path_;
  std::mutex mu_;
  std::string cached_;
  long long mtime_ns_ = -1;
  long long size_ = -1;
  long long ino_ = -1;
  std::string seen_;
  std::chrono::steady_clock::time_point loaded_at_{};
  bool loaded_ = false;
};

}  // namespace meteorcloud::detail
