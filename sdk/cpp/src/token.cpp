#include "token.hpp"

#include <sys/stat.h>

#include <cerrno>
#include <cstring>
#include <fstream>
#include <sstream>

#include "meteorcloud/errors.hpp"
#include "util.hpp"

namespace meteorcloud::detail {

std::string TokenSource::get() {
  std::lock_guard<std::mutex> lock(mu_);
  return read_locked(false);
}

bool TokenSource::refresh() {
  std::lock_guard<std::mutex> lock(mu_);
  if (path_.empty()) return false;
  std::string before = cached_;
  try {
    return read_locked(true) != before;
  } catch (const Error&) {
    return false;
  }
}

bool TokenSource::fresh(std::chrono::milliseconds d) {
  std::lock_guard<std::mutex> lock(mu_);
  return loaded_ && std::chrono::steady_clock::now() - loaded_at_ < d;
}

std::string TokenSource::read_locked(bool force) {
  if (path_.empty()) {
    note(static_);
    return static_;
  }
  struct stat st {};
  if (::stat(path_.c_str(), &st) != 0) {
    if (!cached_.empty()) return cached_;
    throw ConfigurationError("no_credentials", "Cannot read the token file " + path_ + ": " + std::strerror(errno));
  }
  long long mtime = static_cast<long long>(st.st_mtim.tv_sec) * 1000000000LL + st.st_mtim.tv_nsec;
  long long size = static_cast<long long>(st.st_size);
  long long ino = static_cast<long long>(st.st_ino);
  if (force || cached_.empty() || mtime != mtime_ns_ || size != size_ || ino != ino_) {
    std::ifstream in(path_);
    if (!in) {
      if (!cached_.empty()) return cached_;
      throw ConfigurationError("no_credentials", "Cannot read the token file " + path_);
    }
    std::stringstream ss;
    ss << in.rdbuf();
    std::string token = trim(ss.str());
    if (token.empty()) {
      if (!cached_.empty()) return cached_;
      throw ConfigurationError("no_credentials", "Token file " + path_ + " is empty");
    }
    cached_ = token;
    mtime_ns_ = mtime;
    size_ = size;
    ino_ = ino;
  }
  note(cached_);
  return cached_;
}

void TokenSource::note(const std::string& token) {
  if (token != seen_) {
    seen_ = token;
    loaded_at_ = std::chrono::steady_clock::now();
    loaded_ = true;
  }
}

}  // namespace meteorcloud::detail
