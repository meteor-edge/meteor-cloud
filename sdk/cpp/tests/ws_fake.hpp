// A scripted WebSocket server on 127.0.0.1 for the unit tests. Each upgrade
// runs the session function on its own thread; plain HTTP requests get the
// http handler (default 404). A session can refuse the upgrade with a status.
#pragma once

#include <atomic>
#include <functional>
#include <mutex>
#include <string>
#include <thread>
#include <vector>

#include <meteorcloud/models.hpp>

class WsPeer {
 public:
  explicit WsPeer(int fd) : fd_(fd) {}
  /** Sends a text frame; fragments splits it into that many frames. */
  void send_text(const std::string& text, int fragments = 1);
  void send_json(const meteorcloud::Json& j) { send_text(j.dump()); }
  void send_raw(const std::string& bytes);
  void ping(const std::string& payload = "p");
  void close(int code, const std::string& reason = "");
  /** The next text message from the client (pongs and pings noted), or "" when it closed or after timeout_ms. */
  std::string read(int timeout_ms = 5000);
  /** The next message as JSON whose "op" is op, skipping others. */
  meteorcloud::Json expect(const std::string& op, int timeout_ms = 5000);
  bool got_pong() const { return pong_; }
  int client_close_code() const { return close_code_; }
  std::string headers;  // the upgrade request

 private:
  void frame(std::uint8_t op, const std::string& payload);
  int fd_;
  std::string buf_;
  bool pong_ = false;
  int close_code_ = 0;
};

class WsFake {
 public:
  using Session = std::function<void(WsPeer&)>;
  /** sessions[i] runs for the i-th upgrade; later upgrades reuse the last. refuse[i] != 0 answers that upgrade with the status. */
  WsFake(std::vector<Session> sessions, std::vector<int> refuse = {});
  ~WsFake();
  std::string endpoint() const { return "http://127.0.0.1:" + std::to_string(port_); }
  int upgrades() const { return upgrades_.load(); }
  /** Answers plain HTTP requests: method, path → status, body. */
  std::function<std::pair<int, std::string>(const std::string&, const std::string&)> http;

 private:
  void serve();
  void handle(int fd);
  std::vector<Session> sessions_;
  std::vector<int> refuse_;
  int listen_fd_ = -1;
  int port_ = 0;
  std::atomic<bool> stop_{false};
  std::atomic<int> upgrades_{0};
  std::thread thread_;
  std::mutex mu_;
  std::vector<std::thread> workers_;
};
