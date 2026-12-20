#include "meteorcloud/config.hpp"

#include <arpa/inet.h>

#include <cmath>
#include <cstdlib>
#include <cstring>

#include "meteorcloud/errors.hpp"
#include "util.hpp"

namespace meteorcloud {

namespace {

bool truthy(const std::string& v) {
  auto s = detail::lower(detail::trim(v));
  return s == "1" || s == "true" || s == "yes";
}

std::optional<std::chrono::milliseconds> seconds(const std::optional<std::string>& raw, const std::string& name) {
  if (!raw) return std::nullopt;
  std::string v = detail::trim(*raw);
  if (v.empty()) return std::nullopt;
  char* end = nullptr;
  double secs = std::strtod(v.c_str(), &end);
  if (end == v.c_str() || *end != '\0' || !std::isfinite(secs) || secs < 0) {
    throw ConfigurationError("bad_setting", name + " must be a number of seconds");
  }
  return std::chrono::milliseconds(static_cast<long long>(std::llround(secs * 1000)));
}

/** The host of an http(s) URL, without brackets; empty when there is none. */
std::string url_host(const std::string& url) {
  auto scheme = url.find("://");
  if (scheme == std::string::npos) return "";
  std::string rest = url.substr(scheme + 3);
  rest = rest.substr(0, rest.find_first_of("/?#"));
  auto at = rest.rfind('@');
  if (at != std::string::npos) rest = rest.substr(at + 1);
  if (!rest.empty() && rest[0] == '[') {
    auto close = rest.find(']');
    return close == std::string::npos ? "" : rest.substr(1, close - 1);
  }
  return rest.substr(0, rest.find(':'));
}

}  // namespace

bool is_local_host(const std::string& raw) {
  std::string host = detail::lower(raw);
  if (host == "localhost") return true;
  if (host.size() > 10 && host.compare(host.size() - 10, 10, ".localhost") == 0) return true;
  if (host.find(':') != std::string::npos) host = host.substr(0, host.find('%'));  // IPv6 zone, e.g. fe80::1%eth0
  unsigned char v4[4];
  in_addr legacy{};
  // inet_aton also reads the forms curl resolves itself, such as 134744072 or 0x7f.1.
  bool numeric = inet_pton(AF_INET, host.c_str(), v4) == 1;
  if (!numeric && host.find(':') == std::string::npos && inet_aton(host.c_str(), &legacy) == 1) {
    std::memcpy(v4, &legacy.s_addr, 4);
    numeric = true;
  }
  if (numeric) {
    return v4[0] == 127 || v4[0] == 10 || (v4[0] == 172 && v4[1] >= 16 && v4[1] <= 31) ||
           (v4[0] == 192 && v4[1] == 168) || (v4[0] == 169 && v4[1] == 254);
  }
  unsigned char v6[16];
  if (inet_pton(AF_INET6, host.c_str(), v6) == 1) {
    static const unsigned char loopback[16] = {0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1};
    if (std::memcmp(v6, loopback, 16) == 0) return true;
    static const unsigned char mapped[12] = {0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0xff, 0xff};
    if (std::memcmp(v6, mapped, 12) == 0) {
      char buf[INET_ADDRSTRLEN];
      inet_ntop(AF_INET, v6 + 12, buf, sizeof buf);
      return is_local_host(buf);
    }
    return (v6[0] & 0xfe) == 0xfc || (v6[0] == 0xfe && (v6[1] & 0xc0) == 0x80);  // fc00::/7, fe80::/10
  }
  return !host.empty() && host.find('.') == std::string::npos;
}

Config Config::from_env() {
  return from_lookup([](const std::string& name) -> std::optional<std::string> {
    const char* v = std::getenv(name.c_str());
    if (!v) return std::nullopt;
    return std::string(v);
  });
}

Config Config::from_map(const std::map<std::string, std::string>& env) {
  return from_lookup([&env](const std::string& name) -> std::optional<std::string> {
    auto it = env.find(name);
    if (it == env.end()) return std::nullopt;
    return it->second;
  });
}

Config Config::from_lookup(const std::function<std::optional<std::string>(const std::string&)>& lookup) {
  auto get = [&](const std::string& name) {
    auto v = lookup(name);
    return v ? detail::trim(*v) : std::string();
  };
  Config c;
  c.endpoint = get("METEORCLOUD_ENDPOINT");
  c.token = get("METEORCLOUD_TOKEN");
  c.token_file = get("METEORCLOUD_TOKEN_FILE");
  c.app_id = get("METEORCLOUD_APP_ID");
  c.device_id = get("METEORCLOUD_DEVICE_ID");
  c.environment = get("METEORCLOUD_ENVIRONMENT");
  c.ca_file = get("METEORCLOUD_CA_FILE");
  c.allow_insecure = truthy(get("METEORCLOUD_ALLOW_INSECURE"));
  if (c.token.empty() && c.token_file.empty()) c.token_file = kDefaultTokenFile;
  if (auto t = seconds(lookup("METEORCLOUD_TIMEOUT"), "METEORCLOUD_TIMEOUT")) c.timeout = *t;
  if (auto r = seconds(lookup("METEORCLOUD_RETRY_TIME"), "METEORCLOUD_RETRY_TIME")) c.retry_time = *r;
  c.validate();
  return c;
}

void Config::validate() {
  std::string e = detail::trim(endpoint);
  while (!e.empty() && e.back() == '/') e.pop_back();
  if (e.empty()) {
    throw ConfigurationError("no_endpoint", "No endpoint. Set METEORCLOUD_ENDPOINT, for example https://data.example.com");
  }
  bool https = e.rfind("https://", 0) == 0;
  bool http = e.rfind("http://", 0) == 0;
  if (!https && !http) throw ConfigurationError("bad_endpoint", "METEORCLOUD_ENDPOINT must start with https:// or http://");
  std::string host = url_host(e);
  if (host.empty()) throw ConfigurationError("bad_endpoint", "METEORCLOUD_ENDPOINT \"" + e + "\" is not a URL");
  if (http && !allow_insecure && !is_local_host(host)) {
    throw ConfigurationError("insecure_endpoint",
                             "METEORCLOUD_ENDPOINT uses http:// to a public address, which would send the token "
                             "unencrypted. Use https://, or set METEORCLOUD_ALLOW_INSECURE=true if you accept that.");
  }
  endpoint = e;
  token = detail::trim(token);
  token_file = detail::trim(token_file);
  if (!token.empty()) token_file.clear();
  if (token.empty() && token_file.empty()) {
    throw ConfigurationError("no_credentials", "No credentials. Set METEORCLOUD_TOKEN_FILE (or METEORCLOUD_TOKEN).");
  }
  if (timeout.count() <= 0) timeout = std::chrono::milliseconds(10000);
  if (retry_time.count() < 0) retry_time = std::chrono::milliseconds(0);
  if (reconnect_max_delay.count() <= 0) reconnect_max_delay = std::chrono::milliseconds(30000);
  if (subscription_buffer == 0) subscription_buffer = 1000;
  if (poll_interval.count() <= 0) poll_interval = std::chrono::milliseconds(2000);
}

}  // namespace meteorcloud
