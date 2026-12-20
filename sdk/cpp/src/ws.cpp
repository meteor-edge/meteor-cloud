#include "ws.hpp"

#include <curl/curl.h>
#include <poll.h>
#include <unistd.h>

#include <array>
#include <cstring>

#include "util.hpp"

namespace meteorcloud::detail {

namespace {

constexpr const char* kGuid = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11";
constexpr std::uint8_t kText = 0x1, kBinary = 0x2, kContinuation = 0x0, kClose = 0x8, kPing = 0x9, kPong = 0xA;

std::uint32_t rotl(std::uint32_t x, int n) { return (x << n) | (x >> (32 - n)); }

std::string random_bytes(std::size_t n) {
  std::string out;
  while (out.size() < n) {
    std::string k = random_key();  // 32 hex characters from 16 random bytes
    for (std::size_t i = 0; i + 1 < k.size() && out.size() < n; i += 2) {
      out.push_back(static_cast<char>(std::stoi(k.substr(i, 2), nullptr, 16)));
    }
  }
  return out;
}

}  // namespace

std::string sha1(const std::string& data) {
  std::uint32_t h[5] = {0x67452301, 0xefcdab89, 0x98badcfe, 0x10325476, 0xc3d2e1f0};
  std::string m = data;
  std::uint64_t bits = static_cast<std::uint64_t>(data.size()) * 8;
  m.push_back(static_cast<char>(0x80));
  while (m.size() % 64 != 56) m.push_back('\0');
  for (int i = 7; i >= 0; i--) m.push_back(static_cast<char>((bits >> (8 * i)) & 0xff));
  for (std::size_t off = 0; off < m.size(); off += 64) {
    std::uint32_t w[80];
    for (int i = 0; i < 16; i++) {
      const auto* p = reinterpret_cast<const unsigned char*>(m.data() + off + 4 * i);
      w[i] = (std::uint32_t(p[0]) << 24) | (std::uint32_t(p[1]) << 16) | (std::uint32_t(p[2]) << 8) | p[3];
    }
    for (int i = 16; i < 80; i++) w[i] = rotl(w[i - 3] ^ w[i - 8] ^ w[i - 14] ^ w[i - 16], 1);
    std::uint32_t a = h[0], b = h[1], c = h[2], d = h[3], e = h[4];
    for (int i = 0; i < 80; i++) {
      std::uint32_t f, k;
      if (i < 20) {
        f = (b & c) | (~b & d), k = 0x5a827999;
      } else if (i < 40) {
        f = b ^ c ^ d, k = 0x6ed9eba1;
      } else if (i < 60) {
        f = (b & c) | (b & d) | (c & d), k = 0x8f1bbcdc;
      } else {
        f = b ^ c ^ d, k = 0xca62c1d6;
      }
      std::uint32_t t = rotl(a, 5) + f + e + k + w[i];
      e = d, d = c, c = rotl(b, 30), b = a, a = t;
    }
    h[0] += a, h[1] += b, h[2] += c, h[3] += d, h[4] += e;
  }
  std::string out;
  for (int i = 0; i < 20; i++) out.push_back(static_cast<char>(h[i / 4] >> (24 - 8 * (i % 4))));
  return out;
}

std::string base64(const std::string& data) {
  static const char* t = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
  std::string out;
  std::size_t i = 0;
  for (; i + 2 < data.size(); i += 3) {
    std::uint32_t v = (std::uint32_t(static_cast<unsigned char>(data[i])) << 16) |
                      (std::uint32_t(static_cast<unsigned char>(data[i + 1])) << 8) | static_cast<unsigned char>(data[i + 2]);
    out += {t[v >> 18], t[(v >> 12) & 63], t[(v >> 6) & 63], t[v & 63]};
  }
  if (i + 1 == data.size()) {
    std::uint32_t v = std::uint32_t(static_cast<unsigned char>(data[i])) << 16;
    out += {t[v >> 18], t[(v >> 12) & 63], '=', '='};
  } else if (i + 2 == data.size()) {
    std::uint32_t v = (std::uint32_t(static_cast<unsigned char>(data[i])) << 16) |
                      (std::uint32_t(static_cast<unsigned char>(data[i + 1])) << 8);
    out += {t[v >> 18], t[(v >> 12) & 63], t[(v >> 6) & 63], '='};
  }
  return out;
}

namespace {
int on_dial_progress(void* user, curl_off_t, curl_off_t, curl_off_t, curl_off_t) {
  const auto* stop = static_cast<const std::atomic<bool>*>(user);
  return stop && stop->load() ? 1 : 0;  // abort the connect when the client closes
}
}  // namespace

std::unique_ptr<WsConnection> WsConnection::dial(const Config& config, const std::string& path, const std::string& token,
                                                 const std::string& user_agent, const std::atomic<bool>* stop,
                                                 int wake_fd) {
  std::unique_ptr<WsConnection> ws(new WsConnection());
  CURL* h = curl_easy_init();
  if (!h) throw std::runtime_error("cannot create a curl handle");
  ws->curl_ = h;
  // endpoint is http(s)://host[:port][/prefix]; the WebSocket path goes after the prefix.
  const std::string& e = config.endpoint;
  std::string rest = e.substr(e.find("://") + 3);
  std::string authority = rest.substr(0, rest.find('/'));
  std::string prefix = rest.find('/') == std::string::npos ? "" : rest.substr(rest.find('/'));
  curl_easy_setopt(h, CURLOPT_URL, e.c_str());
  curl_easy_setopt(h, CURLOPT_CONNECT_ONLY, 1L);
  curl_easy_setopt(h, CURLOPT_NOSIGNAL, 1L);
  curl_easy_setopt(h, CURLOPT_CONNECTTIMEOUT_MS, static_cast<long>(config.timeout.count()));
  curl_easy_setopt(h, CURLOPT_SSLVERSION, CURL_SSLVERSION_TLSv1_2);
  // The upgrade is HTTP/1.1: without this a libcurl with HTTP/2 offers h2 in ALPN and an h2 server takes it.
  curl_easy_setopt(h, CURLOPT_HTTP_VERSION, static_cast<long>(CURL_HTTP_VERSION_1_1));
  curl_easy_setopt(h, CURLOPT_NOPROGRESS, 0L);
  curl_easy_setopt(h, CURLOPT_XFERINFOFUNCTION, on_dial_progress);
  curl_easy_setopt(h, CURLOPT_XFERINFODATA, const_cast<std::atomic<bool>*>(stop));
  if (!config.ca_file.empty()) curl_easy_setopt(h, CURLOPT_CAINFO, config.ca_file.c_str());
  CURLcode rc = curl_easy_perform(h);
  if (rc != CURLE_OK) throw std::runtime_error(curl_easy_strerror(rc));
  curl_socket_t fd = CURL_SOCKET_BAD;
  curl_easy_getinfo(h, CURLINFO_ACTIVESOCKET, &fd);
  if (fd == CURL_SOCKET_BAD) throw std::runtime_error("no socket");
  ws->fd_ = static_cast<long>(fd);

  const std::string key = base64(random_bytes(16));
  std::string req = "GET " + prefix + path + " HTTP/1.1\r\nHost: " + authority +
                    "\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Version: 13\r\nSec-WebSocket-Key: " + key +
                    "\r\nAuthorization: Bearer " + token + "\r\nUser-Agent: " + user_agent + "\r\n\r\n";
  ws->write_all(req.data(), req.size());

  auto deadline = std::chrono::steady_clock::now() + config.timeout;
  std::size_t end;
  while ((end = ws->rbuf_.find("\r\n\r\n")) == std::string::npos) {
    if (ws->rbuf_.size() > 16384) throw std::runtime_error("upgrade answer too long");
    auto left = std::chrono::duration_cast<std::chrono::milliseconds>(deadline - std::chrono::steady_clock::now());
    if (left.count() <= 0) throw std::runtime_error("no answer to the upgrade in time");
    if (stop && stop->load()) throw std::runtime_error("closed");
    pollfd p[2] = {{static_cast<int>(ws->fd_), POLLIN, 0}, {wake_fd, POLLIN, 0}};
    ::poll(p, wake_fd >= 0 ? 2 : 1, static_cast<int>(std::min<long long>(left.count(), 200)));
    if (wake_fd >= 0 && (p[1].revents & POLLIN)) {
      std::uint64_t drained;
      while (::read(wake_fd, &drained, sizeof drained) > 0) {
      }
    }
    if (stop && stop->load()) throw std::runtime_error("closed");
    if (!ws->fill()) throw std::runtime_error("connection closed during the upgrade");
  }
  std::string head = ws->rbuf_.substr(0, end);
  ws->rbuf_.erase(0, end + 4);
  int status = 0;
  auto sp = head.find(' ');
  if (sp != std::string::npos) status = std::atoi(head.c_str() + sp + 1);
  if (status != 101) throw HandshakeError(status, "the upgrade was answered with HTTP " + std::to_string(status));
  std::string accept;
  std::size_t pos = head.find("\r\n");
  while (pos != std::string::npos && pos < head.size()) {
    std::size_t next = head.find("\r\n", pos + 2);
    std::string line = head.substr(pos + 2, next == std::string::npos ? std::string::npos : next - pos - 2);
    auto colon = line.find(':');
    if (colon != std::string::npos && lower(trim(line.substr(0, colon))) == "sec-websocket-accept") {
      accept = trim(line.substr(colon + 1));
    }
    pos = next;
  }
  if (accept != base64(sha1(key + kGuid))) throw std::runtime_error("bad Sec-WebSocket-Accept");
  return ws;
}

WsConnection::~WsConnection() {
  if (curl_) curl_easy_cleanup(static_cast<CURL*>(curl_));
}

bool WsConnection::frame_buffered() const {
  if (rbuf_.size() < 2) return false;
  std::uint64_t len = static_cast<std::uint8_t>(rbuf_[1]) & 0x7f;
  std::size_t hdr = 2;
  if (len == 126) {
    if (rbuf_.size() < 4) return false;
    len = (std::uint64_t(static_cast<std::uint8_t>(rbuf_[2])) << 8) | static_cast<std::uint8_t>(rbuf_[3]);
    hdr = 4;
  } else if (len == 127) {
    if (rbuf_.size() < 10) return false;
    len = 0;
    for (int i = 0; i < 8; i++) len = (len << 8) | static_cast<std::uint8_t>(rbuf_[2 + i]);
    hdr = 10;
  }
  // A frame too big to be read whole is "ready" too: read() refuses it.
  return len > kMaxMessageBytes || rbuf_.size() >= hdr + len;
}

bool WsConnection::wait_readable(std::chrono::milliseconds d, int extra_fd) {
  if (frame_buffered()) return true;
  pollfd p[2] = {{static_cast<int>(fd_), POLLIN, 0}, {extra_fd, POLLIN, 0}};
  int n = ::poll(p, extra_fd >= 0 ? 2 : 1, static_cast<int>(std::max<long long>(0, d.count())));
  return n > 0 && (p[0].revents != 0);
}

void WsConnection::write_all(const char* data, std::size_t n) {
  auto* h = static_cast<CURL*>(curl_);
  std::size_t sent = 0;
  auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(10);
  while (sent < n) {
    size_t k = 0;
    CURLcode rc = curl_easy_send(h, data + sent, n - sent, &k);
    if (rc == CURLE_AGAIN) {
      if (std::chrono::steady_clock::now() > deadline) throw std::runtime_error("send timed out");
      pollfd p{static_cast<int>(fd_), POLLOUT, 0};
      ::poll(&p, 1, 100);
      continue;
    }
    if (rc != CURLE_OK) throw std::runtime_error(std::string("send failed: ") + curl_easy_strerror(rc));
    sent += k;
  }
}

bool WsConnection::fill() {
  char buf[16384];
  for (;;) {
    size_t n = 0;
    CURLcode rc = curl_easy_recv(static_cast<CURL*>(curl_), buf, sizeof buf, &n);
    if (rc == CURLE_AGAIN) return true;
    if (rc != CURLE_OK || n == 0) return false;
    rbuf_.append(buf, n);
    if (n < sizeof buf) return true;
  }
}

void WsConnection::frame(std::uint8_t opcode, const std::string& payload) {
  std::string f;
  f.push_back(static_cast<char>(0x80 | opcode));
  std::size_t n = payload.size();
  if (n < 126) {
    f.push_back(static_cast<char>(0x80 | n));
  } else if (n <= 0xffff) {
    f.push_back(static_cast<char>(0x80 | 126));
    f.push_back(static_cast<char>(n >> 8));
    f.push_back(static_cast<char>(n & 0xff));
  } else {
    f.push_back(static_cast<char>(0x80 | 127));
    for (int i = 7; i >= 0; i--) f.push_back(static_cast<char>((static_cast<std::uint64_t>(n) >> (8 * i)) & 0xff));
  }
  std::string mask = random_bytes(4);  // clients mask every frame
  f += mask;
  for (std::size_t i = 0; i < n; i++) f.push_back(static_cast<char>(payload[i] ^ mask[i % 4]));
  write_all(f.data(), f.size());
}

void WsConnection::send_text(const std::string& text) { frame(kText, text); }
void WsConnection::send_ping() { frame(kPing, ""); }

void WsConnection::close(int code, const std::string& reason) {
  if (close_sent_) return;
  close_sent_ = true;
  std::string p;
  p.push_back(static_cast<char>((code >> 8) & 0xff));
  p.push_back(static_cast<char>(code & 0xff));
  p += reason.substr(0, 120);
  try {
    frame(kClose, p);
  } catch (const std::exception&) {
    // the connection is already gone
  }
}

WsConnection::Result WsConnection::read(std::string& msg) {
  if (closed_) return Result::Closed;
  for (;;) {
    // Parse one frame from what has arrived.
    if (rbuf_.size() >= 2) {
      auto b0 = static_cast<std::uint8_t>(rbuf_[0]), b1 = static_cast<std::uint8_t>(rbuf_[1]);
      bool fin = (b0 & 0x80) != 0, masked = (b1 & 0x80) != 0;
      std::uint8_t op = b0 & 0x0f;
      std::uint64_t len = b1 & 0x7f;
      std::size_t hdr = 2;
      bool whole = true;
      if (len == 126) {
        if (rbuf_.size() < 4) {
          whole = false;
        } else {
          len = (std::uint64_t(static_cast<std::uint8_t>(rbuf_[2])) << 8) | static_cast<std::uint8_t>(rbuf_[3]);
          hdr = 4;
        }
      } else if (len == 127) {
        if (rbuf_.size() < 10) {
          whole = false;
        } else {
          len = 0;
          for (int i = 0; i < 8; i++) len = (len << 8) | static_cast<std::uint8_t>(rbuf_[2 + i]);
          hdr = 10;
        }
      }
      if (whole && masked) {
        close(1002, "masked frame from server");
        closed_ = true;
        close_code_ = 1002;
        return Result::Closed;
      }
      if (whole && len > kMaxMessageBytes) {
        close(1009, "message too big");
        closed_ = true;
        close_code_ = 1009;
        return Result::Closed;
      }
      if (whole && rbuf_.size() >= hdr + len) {
        std::string payload = rbuf_.substr(hdr, static_cast<std::size_t>(len));
        rbuf_.erase(0, hdr + static_cast<std::size_t>(len));
        switch (op) {
          case kText:
          case kBinary:
          case kContinuation:
            if (op != kContinuation) {
              message_.clear();
              in_message_ = true;
            }
            if (!in_message_) break;  // a continuation without a start
            message_ += payload;
            if (message_.size() > kMaxMessageBytes) {
              close(1009, "message too big");
              closed_ = true;
              close_code_ = 1009;
              return Result::Closed;
            }
            if (fin) {
              in_message_ = false;
              msg.swap(message_);
              message_.clear();
              return Result::Message;
            }
            break;
          case kPing:
            try {
              frame(kPong, payload);
            } catch (const std::exception&) {
              closed_ = true;
              return Result::Closed;
            }
            break;
          case kPong:
            pong_ = true;
            break;
          case kClose:
            close_code_ = payload.size() >= 2
                              ? (static_cast<std::uint8_t>(payload[0]) << 8) | static_cast<std::uint8_t>(payload[1])
                              : 1005;
            close_reason_ = payload.size() > 2 ? payload.substr(2) : "";
            close(close_code_ == 1005 ? 1000 : close_code_, "");
            closed_ = true;
            return Result::Closed;
          default:
            break;
        }
        continue;
      }
    }
    std::size_t before = rbuf_.size();
    if (!fill()) {
      closed_ = true;
      return Result::Closed;
    }
    if (rbuf_.size() == before) return Result::Again;
  }
}

}  // namespace meteorcloud::detail
