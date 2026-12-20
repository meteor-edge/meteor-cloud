// Errors thrown by the MeteorCloud SDK. Every error is a meteorcloud::Error;
// catch a subclass, or test kind(). Errors that came from the service carry its
// machine-readable code() (for example "forbidden_stream") and the HTTP status().
#pragma once

#include <stdexcept>
#include <string>

namespace meteorcloud {

enum class ErrorKind {
  Configuration,   // endpoint or token missing, malformed or unreadable
  Authentication,  // token invalid, expired or revoked (401)
  Permission,      // not allowed on this stream or command (403)
  Validation,      // refused as invalid; repeating it will not help
  NotFound,        // 404
  RateLimited,     // 429 until the retry time ran out
  Unavailable,     // unreachable or overloaded until the retry time ran out
  Publish,         // one message rejected; code() says why
  Command,         // a command ended in a state other than SUCCEEDED
  CommandTimeout,  // waiting for a command took longer than allowed (also a CommandError)
  Closed,          // the client or subscription is closed
};

class Error : public std::runtime_error {
 public:
  Error(ErrorKind kind, std::string code, const std::string& message, int status = 0)
      : std::runtime_error(message), kind_(kind), code_(std::move(code)), status_(status) {}
  ErrorKind kind() const noexcept { return kind_; }
  const std::string& code() const noexcept { return code_; }
  /** HTTP status, 0 when the error did not come from a response. */
  int status() const noexcept { return status_; }

 private:
  ErrorKind kind_;
  std::string code_;
  int status_;
};

#define METEORCLOUD_ERROR(Name, Kind)                                                       \
  class Name : public Error {                                                               \
   public:                                                                                  \
    Name(std::string code, const std::string& message, int status = 0)                      \
        : Error(ErrorKind::Kind, std::move(code), message, status) {}                       \
  };

METEORCLOUD_ERROR(ConfigurationError, Configuration)
METEORCLOUD_ERROR(AuthenticationError, Authentication)
METEORCLOUD_ERROR(PermissionDeniedError, Permission)
METEORCLOUD_ERROR(ValidationError, Validation)
METEORCLOUD_ERROR(NotFoundError, NotFound)
METEORCLOUD_ERROR(RateLimitedError, RateLimited)
METEORCLOUD_ERROR(UnavailableError, Unavailable)
METEORCLOUD_ERROR(PublishError, Publish)
METEORCLOUD_ERROR(ClosedError, Closed)
#undef METEORCLOUD_ERROR

/** Throws the SDK error for an HTTP error answer. */
[[noreturn]] void throw_for_status(int status, const std::string& code, const std::string& message);

}  // namespace meteorcloud
