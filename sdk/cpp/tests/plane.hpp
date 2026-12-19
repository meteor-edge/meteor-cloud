// Runs the real MeteorCloud data plane (in-memory storage and bus) for the
// integration tests, with a policy file the test controls. The binary comes from
// METEORCLOUD_DATAPLANE_BIN, or is built once from src/data-plane/go with go.
// Tests skip when METEORCLOUD_SKIP_INTEGRATION is set.
#pragma once

#include <sys/types.h>

#include <map>
#include <string>
#include <vector>

#include <meteorcloud/models.hpp>

inline constexpr const char* kOrg = "11111111-1111-1111-1111-111111111111";

class Plane {
 public:
  Plane();
  ~Plane();
  Plane(const Plane&) = delete;
  Plane& operator=(const Plane&) = delete;

  const std::string& endpoint() const { return endpoint_; }
  /** Adds an application with permissions {publish, subscribe, read, receive_commands, send_commands}. */
  void add_app(const std::string& slug, const meteorcloud::Json& permissions);
  /** Issues a credential for the application, optionally for one device. */
  std::string token(const std::string& slug, const std::string& device_id = "");
  /** Removes the credential of token. */
  void revoke(const std::string& token);
  std::string log() const;

  static bool skip();

 private:
  void apply();

  std::string dir_;
  std::string endpoint_;
  pid_t pid_ = -1;
  int n_ = 0;
  std::map<std::string, meteorcloud::Json> apps_;
  std::vector<meteorcloud::Json> creds_;
};
