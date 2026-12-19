// Internal helpers.
#pragma once

#include <string>

namespace meteorcloud::detail {

/** A UUIDv7: time ordered, so the service's id index stays compact. */
std::string message_id();
/** A random key, 32 hex characters. */
std::string random_key();
std::string trim(const std::string& s);
std::string lower(std::string s);
/** Percent-encodes everything but unreserved characters. */
std::string url_encode(const std::string& s);

}  // namespace meteorcloud::detail
