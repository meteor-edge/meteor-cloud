// How a client reaches MeteorCloud. Most applications use Config::from_env():
// MeteorCloud sets the variables for applications it deploys to a device, and a
// cloud application sets the same ones itself.
//
//   METEORCLOUD_ENDPOINT        base URL of the data API, e.g. https://data.example.com
//   METEORCLOUD_TOKEN_FILE      file holding the application token (default /run/secrets/meteorcloud-token)
//   METEORCLOUD_TOKEN           the token itself; prefer the file
//   METEORCLOUD_APP_ID, METEORCLOUD_DEVICE_ID, METEORCLOUD_ENVIRONMENT  informational
//   METEORCLOUD_CA_FILE         CA bundle for a private certificate authority
//   METEORCLOUD_TIMEOUT         seconds for one HTTP request (default 10)
//   METEORCLOUD_RETRY_TIME      seconds to keep retrying a failed call (default 30, 0 = no retries)
//   METEORCLOUD_ALLOW_INSECURE  true allows http:// to a public address
//
// The identity a call acts as always comes from the token.
#pragma once

#include <chrono>
#include <cstddef>
#include <functional>
#include <map>
#include <optional>
#include <string>

namespace meteorcloud {

inline constexpr const char* kDefaultTokenFile = "/run/secrets/meteorcloud-token";

struct Config {
  std::string endpoint;
  std::string token;
  std::string token_file;
  std::string app_id;
  std::string device_id;
  std::string environment;
  std::string ca_file;
  /** Limit for one HTTP request. */
  std::chrono::milliseconds timeout{10000};
  /** How long a call keeps retrying network errors, overload and rate limits; 0 means no retries. */
  std::chrono::milliseconds retry_time{30000};
  /** Longest pause between reconnects of the live connection. */
  std::chrono::milliseconds reconnect_max_delay{30000};
  /** Events a subscription holds before the SDK stops reading (backpressure). */
  std::size_t subscription_buffer = 1000;
  /** How often command handlers ask for pending commands. */
  std::chrono::milliseconds poll_interval{2000};
  /** Allow http:// to a public address. The token would travel unencrypted. */
  bool allow_insecure = false;

  /** Reads the METEORCLOUD_* environment variables. Throws ConfigurationError. */
  static Config from_env();
  /** Reads settings with the same names as the variables through lookup. */
  static Config from_lookup(const std::function<std::optional<std::string>(const std::string&)>& lookup);
  /** Reads settings from a map with the same names as the variables. */
  static Config from_map(const std::map<std::string, std::string>& env);

  /** Checks the settings and trims the endpoint. Throws ConfigurationError. */
  void validate();
};

/** Whether plain http is acceptable: this machine, a private address, or a single-label host name. */
bool is_local_host(const std::string& host);

}  // namespace meteorcloud
