// A small HTTP server on 127.0.0.1 for the unit tests. Each request goes to the
// handler; every request is recorded.
#pragma once

#include <atomic>
#include <functional>
#include <map>
#include <mutex>
#include <string>
#include <thread>
#include <vector>

#include <meteorcloud/models.hpp>

struct FakeRequest {
  std::string method;
  std::string path;   // without the query
  std::string query;  // raw, without "?"
  std::map<std::string, std::string> headers;  // lower-case names
  std::string body;

  meteorcloud::Json json() const { return meteorcloud::Json::parse(body); }
  /** One decoded query parameter, "" when absent. */
  std::string param(const std::string& name) const;
};

struct FakeResponse {
  int status = 200;
  std::string body;
  std::map<std::string, std::string> headers;
  /** Close the connection without answering. */
  bool drop = false;
  int delay_ms = 0;

  static FakeResponse json(int status, const meteorcloud::Json& j) { return {status, j.dump(), {}, false, 0}; }
  static FakeResponse error(int status, const std::string& code, const std::string& message = "refused") {
    return json(status, {{"error", {{"code", code}, {"message", message}}}});
  }
};

class FakeServer {
 public:
  using Handler = std::function<FakeResponse(const FakeRequest&)>;
  explicit FakeServer(Handler handler);
  ~FakeServer();

  std::string endpoint() const { return "http://127.0.0.1:" + std::to_string(port_); }
  std::vector<FakeRequest> requests();

 private:
  void serve();
  void handle(int fd);

  Handler handler_;
  int listen_fd_ = -1;
  int port_ = 0;
  std::atomic<bool> stop_{false};
  std::thread thread_;
  std::mutex mu_;
  std::vector<FakeRequest> requests_;
  std::vector<std::thread> workers_;
};

/** Answers a publish with one result per message, all with status. */
FakeResponse store_all(const FakeRequest& r, const std::string& status = "stored");
