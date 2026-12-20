#include "ws_fake.hpp"

#include <arpa/inet.h>
#include <netinet/in.h>
#include <poll.h>
#include <sys/socket.h>
#include <unistd.h>

#include <chrono>
#include <stdexcept>

#include "ws.hpp"

namespace {

bool recv_some(int fd, std::string& buf, int timeout_ms) {
  pollfd p{fd, POLLIN, 0};
  if (::poll(&p, 1, timeout_ms) <= 0) return true;  // nothing yet
  char tmp[65536];
  ssize_t n = ::recv(fd, tmp, sizeof tmp, 0);
  if (n <= 0) return false;
  buf.append(tmp, static_cast<std::size_t>(n));
  return true;
}

void send_all(int fd, const std::string& s) {
  std::size_t sent = 0;
  while (sent < s.size()) {
    ssize_t n = ::send(fd, s.data() + sent, s.size() - sent, MSG_NOSIGNAL);
    if (n <= 0) return;
    sent += static_cast<std::size_t>(n);
  }
}

}  // namespace

void WsPeer::frame(std::uint8_t op, const std::string& payload) {
  std::string f;
  f.push_back(static_cast<char>(op));
  std::size_t n = payload.size();
  if (n < 126) {
    f.push_back(static_cast<char>(n));
  } else if (n <= 0xffff) {
    f.push_back(static_cast<char>(126));
    f.push_back(static_cast<char>(n >> 8));
    f.push_back(static_cast<char>(n & 0xff));
  } else {
    f.push_back(static_cast<char>(127));
    for (int i = 7; i >= 0; i--) f.push_back(static_cast<char>((static_cast<std::uint64_t>(n) >> (8 * i)) & 0xff));
  }
  send_all(fd_, f + payload);
}

void WsPeer::send_text(const std::string& text, int fragments) {
  std::size_t part = text.size() / static_cast<std::size_t>(fragments) + 1;
  for (int i = 0; i < fragments; i++) {
    std::string piece = text.substr(std::min(text.size(), i * part), part);
    std::uint8_t op = static_cast<std::uint8_t>(i == 0 ? 0x1 : 0x0);
    if (i == fragments - 1) op |= 0x80;
    frame(op, piece);
  }
}

void WsPeer::send_raw(const std::string& bytes) { send_all(fd_, bytes); }
void WsPeer::ping(const std::string& payload) { frame(0x89, payload); }

void WsPeer::close(int code, const std::string& reason) {
  std::string p;
  p.push_back(static_cast<char>(code >> 8));
  p.push_back(static_cast<char>(code & 0xff));
  frame(0x88, p + reason);
  ::shutdown(fd_, SHUT_WR);
}

std::string WsPeer::read(int timeout_ms) {
  auto deadline = std::chrono::steady_clock::now() + std::chrono::milliseconds(timeout_ms);
  for (;;) {
    while (buf_.size() >= 6) {
      auto b0 = static_cast<std::uint8_t>(buf_[0]), b1 = static_cast<std::uint8_t>(buf_[1]);
      std::uint64_t len = b1 & 0x7f;
      std::size_t hdr = 2;
      if (len == 126) {
        if (buf_.size() < 4) break;
        len = (std::uint64_t(static_cast<std::uint8_t>(buf_[2])) << 8) | static_cast<std::uint8_t>(buf_[3]);
        hdr = 4;
      } else if (len == 127) {
        if (buf_.size() < 10) break;
        len = 0;
        for (int i = 0; i < 8; i++) len = (len << 8) | static_cast<std::uint8_t>(buf_[2 + i]);
        hdr = 10;
      }
      if (!(b1 & 0x80)) throw std::runtime_error("client frame not masked");
      if (buf_.size() < hdr + 4 + len) break;
      std::string mask = buf_.substr(hdr, 4);
      std::string payload = buf_.substr(hdr + 4, static_cast<std::size_t>(len));
      for (std::size_t i = 0; i < payload.size(); i++) payload[i] = static_cast<char>(payload[i] ^ mask[i % 4]);
      buf_.erase(0, hdr + 4 + static_cast<std::size_t>(len));
      std::uint8_t op = b0 & 0x0f;
      if (op == 0x1) return payload;
      if (op == 0xA) pong_ = true;
      if (op == 0x9) frame(0x8A, payload);
      if (op == 0x8) {
        close_code_ = payload.size() >= 2 ? (static_cast<std::uint8_t>(payload[0]) << 8) | static_cast<std::uint8_t>(payload[1]) : 1005;
        return "";
      }
    }
    auto left = std::chrono::duration_cast<std::chrono::milliseconds>(deadline - std::chrono::steady_clock::now());
    if (left.count() <= 0) return "";
    if (!recv_some(fd_, buf_, static_cast<int>(std::min<long long>(left.count(), 50)))) return "";
  }
}

meteorcloud::Json WsPeer::expect(const std::string& op, int timeout_ms) {
  auto deadline = std::chrono::steady_clock::now() + std::chrono::milliseconds(timeout_ms);
  while (std::chrono::steady_clock::now() < deadline) {
    std::string m = read(timeout_ms);
    if (m.empty()) return nullptr;
    auto j = meteorcloud::Json::parse(m);
    if (j.value("op", "") == op) return j;
  }
  return nullptr;
}

WsFake::WsFake(std::vector<Session> sessions, std::vector<int> refuse)
    : sessions_(std::move(sessions)), refuse_(std::move(refuse)) {
  listen_fd_ = ::socket(AF_INET, SOCK_STREAM, 0);
  int one = 1;
  ::setsockopt(listen_fd_, SOL_SOCKET, SO_REUSEADDR, &one, sizeof one);
  sockaddr_in addr{};
  addr.sin_family = AF_INET;
  addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
  if (::bind(listen_fd_, reinterpret_cast<sockaddr*>(&addr), sizeof addr) != 0 || ::listen(listen_fd_, 64) != 0) {
    throw std::runtime_error("ws fake cannot listen");
  }
  socklen_t len = sizeof addr;
  ::getsockname(listen_fd_, reinterpret_cast<sockaddr*>(&addr), &len);
  port_ = ntohs(addr.sin_port);
  thread_ = std::thread([this] { serve(); });
}

WsFake::~WsFake() {
  stop_.store(true);
  thread_.join();
  ::close(listen_fd_);
  for (auto& w : workers_) w.join();
}

void WsFake::serve() {
  while (!stop_.load()) {
    pollfd p{listen_fd_, POLLIN, 0};
    if (::poll(&p, 1, 50) <= 0) continue;
    int fd = ::accept(listen_fd_, nullptr, nullptr);
    if (fd < 0) continue;
    std::lock_guard<std::mutex> lock(mu_);
    workers_.emplace_back([this, fd] { handle(fd); });
  }
}

void WsFake::handle(int fd) {
  std::string buf;
  auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(5);
  while (buf.find("\r\n\r\n") == std::string::npos && std::chrono::steady_clock::now() < deadline) {
    if (!recv_some(fd, buf, 50)) break;
  }
  auto end = buf.find("\r\n\r\n");
  if (end == std::string::npos) {
    ::close(fd);
    return;
  }
  std::string head = buf.substr(0, end);
  std::string lower_head = head;
  for (auto& c : lower_head) c = static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
  std::string method = head.substr(0, head.find(' '));
  std::string path = head.substr(head.find(' ') + 1);
  path = path.substr(0, path.find(' '));
  if (lower_head.find("upgrade: websocket") == std::string::npos) {
    auto [status, body] = http ? http(method, path) : std::make_pair(404, std::string(R"({"error":{"code":"not_found"}})"));
    send_all(fd, "HTTP/1.1 " + std::to_string(status) + " X\r\nContent-Type: application/json\r\nConnection: close\r\nContent-Length: " +
                     std::to_string(body.size()) + "\r\n\r\n" + body);
    ::close(fd);
    return;
  }
  int n = upgrades_++;
  int refuse = n < static_cast<int>(refuse_.size()) ? refuse_[static_cast<std::size_t>(n)] : 0;
  if (refuse) {
    std::string body = R"({"error":{"code":"refused"}})";
    send_all(fd, "HTTP/1.1 " + std::to_string(refuse) + " Refused\r\nConnection: close\r\nContent-Length: " +
                     std::to_string(body.size()) + "\r\n\r\n" + body);
    ::close(fd);
    return;
  }
  auto k = lower_head.find("sec-websocket-key:");
  std::string key = head.substr(k + 18, head.find("\r\n", k) - k - 18);
  while (!key.empty() && key.front() == ' ') key.erase(key.begin());
  std::string accept = meteorcloud::detail::base64(meteorcloud::detail::sha1(key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"));
  send_all(fd, "HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: " + accept +
                   "\r\n\r\n");
  WsPeer peer(fd);
  peer.headers = head;
  auto& session = sessions_[std::min(static_cast<std::size_t>(n), sessions_.size() - 1)];
  try {
    session(peer);
  } catch (const std::exception&) {
  }
  ::close(fd);
}
