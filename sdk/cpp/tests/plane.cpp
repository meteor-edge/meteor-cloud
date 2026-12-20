#include "plane.hpp"

#include <arpa/inet.h>
#include <curl/curl.h>
#include <fcntl.h>
#include <netinet/in.h>
#include <signal.h>
#include <sys/socket.h>
#include <sys/wait.h>
#include <unistd.h>

#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <sstream>
#include <stdexcept>
#include <thread>

#include "../examples/heating-sim/sim.hpp"  // sha256 for the token hashes

namespace fs = std::filesystem;
using meteorcloud::Json;

namespace {

int free_port() {
  int fd = ::socket(AF_INET, SOCK_STREAM, 0);
  sockaddr_in a{};
  a.sin_family = AF_INET;
  a.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
  ::bind(fd, reinterpret_cast<sockaddr*>(&a), sizeof a);
  socklen_t len = sizeof a;
  ::getsockname(fd, reinterpret_cast<sockaddr*>(&a), &len);
  int port = ntohs(a.sin_port);
  ::close(fd);
  return port;
}

std::string pad12(int n) {
  std::string s = std::to_string(n);
  return std::string(12 - s.size(), '0') + s;
}

std::string hash(const std::string& token) {
  auto d = heating::sha256(token);
  static const char* hex = "0123456789abcdef";
  std::string s;
  for (auto b : d) s += {hex[b >> 4], hex[b & 15]};
  return s;
}

std::string binary(const std::string& dir) {
  if (const char* b = std::getenv("METEORCLOUD_DATAPLANE_BIN"); b && *b) return b;
  std::string out = dir + "/dataplane";
  std::string cmd = "cd '" METEORCLOUD_SOURCE_DIR "/../../src/data-plane/go' && go build -o '" + out + "' ./cmd/dataplane";
  if (std::system(cmd.c_str()) != 0) throw std::runtime_error("cannot build the data plane: " + cmd);
  return out;
}

bool healthy(const std::string& url) {
  CURL* h = curl_easy_init();
  curl_easy_setopt(h, CURLOPT_URL, url.c_str());
  curl_easy_setopt(h, CURLOPT_NOBODY, 1L);
  curl_easy_setopt(h, CURLOPT_TIMEOUT_MS, 500L);
  bool ok = curl_easy_perform(h) == CURLE_OK;
  long status = 0;
  curl_easy_getinfo(h, CURLINFO_RESPONSE_CODE, &status);
  curl_easy_cleanup(h);
  return ok && status == 200;
}

}  // namespace

bool Plane::skip() { return std::getenv("METEORCLOUD_SKIP_INTEGRATION") != nullptr; }

Plane::Plane() {
  char tmpl[] = "/tmp/meteorcloud-plane-XXXXXX";
  dir_ = ::mkdtemp(tmpl);
  apply();
  std::string bin = binary(dir_);
  int port = free_port(), ops = free_port();
  endpoint_ = "http://127.0.0.1:" + std::to_string(port);
  std::vector<std::string> env = {
      "PATH=" + std::string(std::getenv("PATH") ? std::getenv("PATH") : ""),
      "DATAPLANE_HTTP_ADDR=127.0.0.1:" + std::to_string(port),
      "DATAPLANE_OPS_ADDR=127.0.0.1:" + std::to_string(ops),
      "DATAPLANE_STORAGE=memory",
      "DATAPLANE_BUS=memory",
      "DATAPLANE_POLICY_FILE=" + dir_ + "/policy.json",
      "DATAPLANE_POLICY_INTERVAL=150ms",
      "DATAPLANE_COMMAND_ACK_TIMEOUT=400ms",
      "DATAPLANE_LIFECYCLE_EVENTS=false",
      "LOG_LEVEL=warn",
  };
  std::string log = dir_ + "/dataplane.log";
  pid_ = ::fork();
  if (pid_ == 0) {
    int fd = ::open(log.c_str(), O_WRONLY | O_CREAT | O_TRUNC, 0600);
    ::dup2(fd, 1);
    ::dup2(fd, 2);
    std::vector<char*> envp;
    for (auto& e : env) envp.push_back(e.data());
    envp.push_back(nullptr);
    char* argv[] = {bin.data(), nullptr};
    ::execve(bin.c_str(), argv, envp.data());
    std::_Exit(127);
  }
  auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(15);
  while (!healthy(endpoint_ + "/healthz")) {
    if (std::chrono::steady_clock::now() > deadline) throw std::runtime_error("data plane did not start: " + this->log());
    std::this_thread::sleep_for(std::chrono::milliseconds(50));
  }
}

Plane::~Plane() {
  if (pid_ > 0) {
    ::kill(pid_, SIGINT);
    for (int i = 0; i < 100; i++) {
      if (::waitpid(pid_, nullptr, WNOHANG) == pid_) {
        pid_ = -1;
        break;
      }
      std::this_thread::sleep_for(std::chrono::milliseconds(50));
    }
    if (pid_ > 0) {
      ::kill(pid_, SIGKILL);
      ::waitpid(pid_, nullptr, 0);
    }
  }
  std::error_code ec;
  fs::remove_all(dir_, ec);
}

std::string Plane::log() const {
  std::ifstream in(dir_ + "/dataplane.log");
  std::stringstream ss;
  ss << in.rdbuf();
  return ss.str();
}

void Plane::add_app(const std::string& slug, const Json& permissions) {
  n_++;
  Json perms = {{"publish", Json::array()},
                {"subscribe", Json::array()},
                {"read", Json::array()},
                {"receive_commands", false},
                {"send_commands", Json::array()}};
  perms.update(permissions);
  apps_[slug] = {{"id", "aaaaaaaa-0000-0000-0000-" + pad12(n_)}, {"organization_id", kOrg}, {"slug", slug}, {"permissions", perms}};
  apply();
}

std::string Plane::token(const std::string& slug, const std::string& device_id) {
  n_++;
  std::string token = "mca_test_" + slug + "_" + std::to_string(n_);
  creds_.push_back({{"id", "cccccccc-0000-0000-0000-" + pad12(n_)},
                    {"organization_id", kOrg},
                    {"application_id", apps_.at(slug)["id"]},
                    {"device_id", device_id.empty() ? Json(nullptr) : Json(device_id)},
                    {"environment", "test"},
                    {"token_hash", hash(token)},
                    {"expires_at", meteorcloud::format_time(std::chrono::system_clock::now() + std::chrono::hours(1))}});
  apply();
  return token;
}

void Plane::revoke(const std::string& token) {
  std::string h = hash(token);
  std::vector<Json> kept;
  for (auto& c : creds_) {
    if (c["token_hash"] != h) kept.push_back(c);
  }
  creds_ = kept;
  apply();
}

void Plane::apply() {
  Json apps = Json::array();
  for (auto& [k, v] : apps_) apps.push_back(v);
  Json policy = {{"generated_at", meteorcloud::format_time(std::chrono::system_clock::now())},
                 {"applications", apps},
                 {"credentials", creds_}};
  std::string path = dir_ + "/policy.json";
  {
    std::ofstream out(path + ".tmp");
    out << policy.dump();
  }
  fs::permissions(path + ".tmp", fs::perms::owner_read | fs::perms::owner_write);
  fs::rename(path + ".tmp", path);
  if (pid_ > 0) std::this_thread::sleep_for(std::chrono::milliseconds(450));  // the plane reads it every 150 ms
}
