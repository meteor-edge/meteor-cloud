#include "transport.hpp"

#include <curl/curl.h>

#include <algorithm>
#include <exception>
#include <cctype>
#include <fstream>
#include <mutex>
#include <random>
#include <sstream>
#include <thread>

#include "meteorcloud/errors.hpp"
#include "util.hpp"

#ifndef METEORCLOUD_VERSION
#define METEORCLOUD_VERSION "0.1.0"
#endif

namespace meteorcloud {
const char* version() { return METEORCLOUD_VERSION; }
}  // namespace meteorcloud

namespace meteorcloud::detail {

namespace {

// A token that was just issued or rotated may take a few seconds to reach the
// data plane, so a 401 shortly after a token was loaded is retried for a while
// instead of failing at once.
constexpr std::chrono::milliseconds kFreshTokenWindow{60000};
constexpr std::chrono::milliseconds kFreshTokenGrace{15000};
constexpr std::chrono::milliseconds kMaxRetryAfter{30000};
constexpr std::size_t kMaxAnswerBytes = 64u << 20;

std::once_flag curl_once;

std::chrono::milliseconds backoff(int attempt) {
  static thread_local std::mt19937_64 gen{std::random_device{}()};
  double limit = std::min(5000.0, 200.0 * static_cast<double>(1ull << std::min(attempt, 16)));
  std::uniform_real_distribution<double> dist(0.0, limit);
  return std::chrono::milliseconds(static_cast<long long>(dist(gen)));
}

bool retry_status(int s) { return s == 429 || s == 502 || s == 503 || s == 504; }

struct Body {
  std::string data;
  bool too_big = false;
};

size_t on_body(char* ptr, size_t size, size_t n, void* user) {
  auto* b = static_cast<Body*>(user);
  if (b->data.size() + size * n > kMaxAnswerBytes) {
    b->too_big = true;
    return 0;
  }
  b->data.append(ptr, size * n);
  return size * n;
}

size_t on_header(char* buffer, size_t size, size_t n, void* user) {
  std::string line(buffer, size * n);
  auto colon = line.find(':');
  if (colon != std::string::npos && lower(trim(line.substr(0, colon))) == "retry-after") {
    *static_cast<std::string*>(user) = trim(line.substr(colon + 1));
  }
  return size * n;
}

int on_progress(void* user, curl_off_t, curl_off_t, curl_off_t, curl_off_t) {
  return static_cast<std::atomic<bool>*>(user)->load() ? 1 : 0;  // abort when the client closes
}

}  // namespace

std::string user_agent() { return std::string("meteorcloud-cpp/") + version(); }

struct Transport::Attempt {
  std::exception_ptr error;  // the SDK error of this attempt, with its subclass kept
  std::string code;
  int status = 0;  // 0 for a network error, -1 for an answer that is not retried
  std::chrono::milliseconds retry_after{0};
  Json body;
};

Transport::Transport(const Config& config, TokenSource& tokens, Logger log)
    : config_(config), tokens_(tokens), log_(std::move(log)) {
  std::call_once(curl_once, [] { curl_global_init(CURL_GLOBAL_DEFAULT); });
  if (!config_.ca_file.empty()) {
    std::ifstream in(config_.ca_file);
    if (!in) throw ConfigurationError("bad_ca_file", "Cannot read METEORCLOUD_CA_FILE " + config_.ca_file);
    std::stringstream ss;
    ss << in.rdbuf();
    if (ss.str().find("-----BEGIN CERTIFICATE-----") == std::string::npos) {
      throw ConfigurationError("bad_ca_file", "METEORCLOUD_CA_FILE holds no PEM certificate");
    }
  }
}

Transport::~Transport() {
  for (void* h : pool_) curl_easy_cleanup(static_cast<CURL*>(h));
}

void* Transport::take_handle() {
  {
    std::lock_guard<std::mutex> lock(mu_);
    if (!pool_.empty()) {
      void* h = pool_.back();
      pool_.pop_back();
      return h;
    }
  }
  return curl_easy_init();
}

void Transport::give_handle(void* h) {
  std::lock_guard<std::mutex> lock(mu_);
  if (pool_.size() < 8) {
    pool_.push_back(h);
  } else {
    curl_easy_cleanup(static_cast<CURL*>(h));
  }
}

void Transport::close() {
  closed_.store(true);
  std::lock_guard<std::mutex> lock(mu_);
  cv_.notify_all();
}

bool Transport::wait(std::chrono::milliseconds d) {
  std::unique_lock<std::mutex> lock(mu_);
  return !cv_.wait_for(lock, d, [this] { return closed_.load(); });
}

Json Transport::request(const std::string& method, const std::string& path, const Query& query,
                        const std::optional<Json>& body) {
  std::string payload;
  if (body) {
    try {
      payload = body->dump();
    } catch (const nlohmann::json::exception& e) {
      throw ValidationError("invalid_payload", std::string("Cannot encode the request: ") + e.what());
    }
  }
  std::string url = config_.endpoint + path;
  for (std::size_t i = 0; i < query.size(); i++) {
    url += (i == 0 ? "?" : "&") + url_encode(query[i].first) + "=" + url_encode(query[i].second);
  }
  const auto deadline = now() + config_.retry_time;
  std::optional<std::chrono::steady_clock::time_point> auth_deadline;
  for (int attempt = 0;; attempt++) {
    if (closed_) throw ClosedError("closed", "The client is closed");
    auto delay = backoff(attempt);
    Attempt a = once(method, url, body ? &payload : nullptr);
    if (!a.error) return a.body;
    if (a.status == 401) {
      bool changed = tokens_.refresh();
      auto t = now();
      if (!auth_deadline) auth_deadline = t + kFreshTokenGrace;
      if (!(changed || tokens_.fresh(kFreshTokenWindow)) || t >= *auth_deadline) std::rethrow_exception(a.error);
      delay = std::max(delay, std::chrono::milliseconds(1000));
    } else if (a.status != 0 && !retry_status(a.status)) {
      std::rethrow_exception(a.error);
    } else if (a.retry_after.count() > 0) {
      delay = std::max(delay, std::min(a.retry_after, kMaxRetryAfter));
    }
    if (now() + delay >= deadline) std::rethrow_exception(a.error);
    if (log_) {
      log_(LogLevel::Warn, "request failed, retrying: " + path + " attempt " + std::to_string(attempt + 1) + " (" +
                               a.code + ")");
    }
    if (sleep_hook) {
      sleep_hook(delay);
    } else if (!wait(delay)) {
      throw ClosedError("closed", "The client is closed");
    }
  }
}

Transport::Attempt Transport::once(const std::string& method, const std::string& url, const std::string* payload) {
  const std::string token = tokens_.get();
  CURL* h = static_cast<CURL*>(take_handle());
  if (!h) {
    Attempt a;
    a.code = "unreachable";
    a.error = std::make_exception_ptr(UnavailableError("unreachable", "Cannot create a curl handle"));
    return a;
  }
  curl_easy_reset(h);
  Body answer;
  std::string retry_after;
  struct curl_slist* headers = nullptr;
  headers = curl_slist_append(headers, ("Authorization: Bearer " + token).c_str());
  headers = curl_slist_append(headers, "Accept: application/json");
  if (payload) headers = curl_slist_append(headers, "Content-Type: application/json");
  headers = curl_slist_append(headers, "Expect:");
  const std::string ua = user_agent();
  curl_easy_setopt(h, CURLOPT_URL, url.c_str());
  curl_easy_setopt(h, CURLOPT_CUSTOMREQUEST, method.c_str());
  curl_easy_setopt(h, CURLOPT_HTTPHEADER, headers);
  curl_easy_setopt(h, CURLOPT_USERAGENT, ua.c_str());
  curl_easy_setopt(h, CURLOPT_NOSIGNAL, 1L);
  curl_easy_setopt(h, CURLOPT_TIMEOUT_MS, static_cast<long>(config_.timeout.count()));
#if LIBCURL_VERSION_NUM >= 0x075500  // 7.85
  curl_easy_setopt(h, CURLOPT_PROTOCOLS_STR, "http,https");
#else
  curl_easy_setopt(h, CURLOPT_PROTOCOLS, static_cast<long>(CURLPROTO_HTTP | CURLPROTO_HTTPS));
#endif
  curl_easy_setopt(h, CURLOPT_FOLLOWLOCATION, 0L);
  curl_easy_setopt(h, CURLOPT_WRITEFUNCTION, on_body);
  curl_easy_setopt(h, CURLOPT_WRITEDATA, &answer);
  curl_easy_setopt(h, CURLOPT_HEADERFUNCTION, on_header);
  curl_easy_setopt(h, CURLOPT_HEADERDATA, &retry_after);
  curl_easy_setopt(h, CURLOPT_NOPROGRESS, 0L);
  curl_easy_setopt(h, CURLOPT_XFERINFOFUNCTION, on_progress);
  curl_easy_setopt(h, CURLOPT_XFERINFODATA, &closed_);
  curl_easy_setopt(h, CURLOPT_SSLVERSION, CURL_SSLVERSION_TLSv1_2);
  if (!config_.ca_file.empty()) curl_easy_setopt(h, CURLOPT_CAINFO, config_.ca_file.c_str());
  if (payload) {
    curl_easy_setopt(h, CURLOPT_POSTFIELDS, payload->data());
    curl_easy_setopt(h, CURLOPT_POSTFIELDSIZE_LARGE, static_cast<curl_off_t>(payload->size()));
  } else if (method == "GET") {
    curl_easy_setopt(h, CURLOPT_HTTPGET, 1L);
  }
  CURLcode rc = curl_easy_perform(h);
  long status = 0;
  curl_easy_getinfo(h, CURLINFO_RESPONSE_CODE, &status);
  curl_slist_free_all(headers);
  give_handle(h);

  Attempt a;
  if (rc == CURLE_ABORTED_BY_CALLBACK) throw ClosedError("closed", "The client is closed");
  if (rc != CURLE_OK) {
    a.code = "unreachable";
    a.error = std::make_exception_ptr(
        UnavailableError("unreachable", std::string("Cannot reach MeteorCloud: ") + curl_easy_strerror(rc)));
    return a;
  }
  a.status = static_cast<int>(status);
  if (status >= 200 && status < 300) {
    if (trim(answer.data).empty()) {
      a.body = nullptr;
      return a;
    }
    try {
      a.body = Json::parse(answer.data);
    } catch (const nlohmann::json::exception& e) {
      a.status = -1;
      a.code = "bad_response";
      a.error = std::make_exception_ptr(UnavailableError(
          "bad_response", std::string("MeteorCloud sent an answer the SDK cannot read: ") + e.what(),
          static_cast<int>(status)));
    }
    return a;
  }
  std::string code, message;
  try {
    Json j = Json::parse(answer.data);
    if (j.is_object() && j.contains("error") && j["error"].is_object()) {
      code = j["error"].value("code", "");
      message = j["error"].value("message", "");
    }
  } catch (const nlohmann::json::exception&) {
    // not JSON: keep the generic message
  }
  // Retry-After in seconds; an HTTP date or anything else is ignored. Long values are capped later anyway.
  if (!retry_after.empty() && retry_after.size() <= 9 &&
      std::all_of(retry_after.begin(), retry_after.end(), [](char c) { return std::isdigit(static_cast<unsigned char>(c)); })) {
    a.retry_after = std::chrono::milliseconds(std::stoll(retry_after) * 1000);
  }
  try {
    throw_for_status(a.status, code, message);
  } catch (const Error& e) {
    a.code = e.code();
    a.error = std::current_exception();
  }
  return a;
}

}  // namespace meteorcloud::detail
