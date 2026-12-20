#include "meteorcloud/errors.hpp"

namespace meteorcloud {

void throw_for_status(int status, const std::string& code, const std::string& message) {
  const std::string text = message.empty() ? "MeteorCloud answered HTTP " + std::to_string(status) : message;
  if (status == 401) throw AuthenticationError(code, text, status);
  if (status == 403) throw PermissionDeniedError(code, text, status);
  if (status == 404) throw NotFoundError(code, text, status);
  if (status == 429) throw RateLimitedError(code, text, status);
  if (status >= 500) throw UnavailableError(code, text, status);
  throw ValidationError(code, text, status);
}

}  // namespace meteorcloud
