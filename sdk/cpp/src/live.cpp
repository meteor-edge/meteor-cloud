#include "live.hpp"

#include <sys/eventfd.h>
#include <unistd.h>

#include <random>

#include "client_impl.hpp"
#include "util.hpp"
#include "ws.hpp"

namespace meteorcloud {

namespace detail {

namespace {

// Close codes of the live connection (contracts/data-plane-v1.md).
constexpr int kCloseSlowConsumer = 4008;
constexpr int kCloseUnauthorized = 4401;
constexpr std::chrono::milliseconds kPingInterval{20000};

std::exception_ptr subscribe_error(const std::string& code, const std::string& message) {
  if (code == "forbidden_stream") return std::make_exception_ptr(PermissionDeniedError(code, message));
  return std::make_exception_ptr(ValidationError(code, message));
}

double jitter() {
  static thread_local std::mt19937_64 gen{std::random_device{}()};
  return std::uniform_real_distribution<double>(0.5, 1.0)(gen);
}

}  // namespace

void end_subscription(SubState& s, std::exception_ptr err) {
  {
    std::lock_guard<std::mutex> lock(s.mu);
    if (s.ended) return;
    s.ended = true;
    s.error = err;
    if (s.waiting && !s.answered) {
      s.answered = true;
      s.answer = err;
    }
  }
  s.cv.notify_all();
}

Live::~Live() { close(); }

void Live::start() {
  if (stop_.load()) throw ClosedError("closed", "The client is closed");
  std::lock_guard<std::mutex> lock(mu_);
  if (started_.exchange(true)) return;
  wake_fd_ = ::eventfd(0, EFD_NONBLOCK | EFD_CLOEXEC);
  thread_ = std::thread([this] { run(); });
}

void Live::wake() {
  if (wake_fd_ >= 0) {
    std::uint64_t one = 1;
    ssize_t n = ::write(wake_fd_, &one, sizeof one);
    (void)n;
  }
  cv_.notify_all();
}

void Live::send(const Json& frame) {
  {
    std::lock_guard<std::mutex> lock(mu_);
    outbox_.push_back(frame.dump());
  }
  wake();
}

void Live::run() {
  int attempt = 0;
  while (!stop_.load()) {
    std::string reason = connect_once(attempt);
    if (stop_.load()) return;
    failures_++;
    const auto& cfg = impl_->config;
    double limit = std::min<double>(static_cast<double>(cfg.reconnect_max_delay.count()),
                                    500.0 * static_cast<double>(1ull << std::min(attempt, 16)));
    auto delay = std::chrono::milliseconds(static_cast<long long>(jitter() * limit));
    attempt++;
    impl_->log(LogLevel::Warn, "live connection down (" + reason + "), reconnecting in " + std::to_string(delay.count()) + " ms");
    std::unique_lock<std::mutex> lock(mu_);
    cv_.wait_for(lock, delay, [this] { return stop_.load() || retry_now_; });
    retry_now_ = false;
  }
}

std::string Live::connect_once(int& attempt) {
  std::string token;
  try {
    token = impl_->tokens.get();
  } catch (const Error& e) {
    // No token yet (missing or empty file): a waiting subscribe learns why.
    refuse_waiting(std::current_exception());
    return e.what();
  }
  std::unique_ptr<WsConnection> ws;
  try {
    ws = WsConnection::dial(impl_->config, "/v1/stream", token, user_agent(), &stop_, wake_fd_);
  } catch (const HandshakeError& e) {
    if (e.status() == 401) {
      if (!impl_->tokens.refresh()) {
        refuse_waiting(std::make_exception_ptr(
            AuthenticationError("unauthorized", "MeteorCloud refused the token for the live connection", 401)));
      }
      return "token refused";
    }
    if (e.status() == 403) {
      refuse_waiting(std::make_exception_ptr(
          PermissionDeniedError("forbidden", "This application may not open a live connection", 403)));
    }
    return e.what();
  } catch (const std::exception& e) {
    return std::string("cannot reach MeteorCloud: ") + e.what();
  }

  {
    // Frames queued for an earlier connection are stale: "ready" sends every subscription again.
    std::lock_guard<std::mutex> lock(mu_);
    outbox_.clear();
  }
  using clock = std::chrono::steady_clock;
  auto last_ping = clock::now();
  bool awaiting_pong = false;
  std::string msg;
  for (;;) {
    if (stop_.load()) {
      ws->close(1000, "client closing");
      break;
    }
    std::deque<std::string> out;
    {
      std::lock_guard<std::mutex> lock(mu_);
      out.swap(outbox_);
    }
    try {
      for (const auto& f : out) ws->send_text(f);
    } catch (const std::exception&) {
      break;  // gone; the read below would say the same
    }
    auto r = ws->read(msg);
    if (r == WsConnection::Result::Closed) break;
    if (r == WsConnection::Result::Message) {
      auto before = clock::now();
      dispatch(msg, attempt);
      // A delivery that waited for a full buffer kept us from reading pongs: no ping timeout for that time.
      if (clock::now() - before > std::chrono::seconds(1)) {
        last_ping = clock::now();
        awaiting_pong = false;
      }
      continue;
    }
    if (ws->take_pong()) awaiting_pong = false;
    if (clock::now() - last_ping >= kPingInterval) {
      if (awaiting_pong) {
        // No pong since the last ping: the connection died without a close.
        ws->close(1001, "no pong");
        break;
      }
      try {
        ws->send_ping();
      } catch (const std::exception&) {
        break;
      }
      awaiting_pong = true;
      last_ping = clock::now();
    }
    ws->wait_readable(std::chrono::milliseconds(200), wake_fd_);
    std::uint64_t drained;
    while (::read(wake_fd_, &drained, sizeof drained) > 0) {
    }
  }
  connected_.store(false);
  int code = ws->close_code();
  if (stop_.load()) return "closed";
  if (code == kCloseUnauthorized) {
    impl_->tokens.refresh();
    return "credential revoked or expired";
  }
  if (code == kCloseSlowConsumer) return "this application reads events too slowly; some live events were skipped";
  if (code == 1006 || code == 1001) return "connection lost";
  return "closed by MeteorCloud (" + std::to_string(code) + " " + ws->close_reason() + ")";
}

void Live::dispatch(const std::string& text, int& attempt) {
  Json frame;
  try {
    frame = Json::parse(text);
  } catch (const Json::exception&) {
    return;
  }
  if (!frame.is_object()) return;
  auto field = [&](const char* k) {
    auto it = frame.find(k);
    return it != frame.end() && it->is_string() ? it->get<std::string>() : std::string();
  };
  const std::string type = field("type"), id = field("id");
  auto find = [&](const std::string& sid) -> std::shared_ptr<SubState> {
    std::lock_guard<std::mutex> lock(mu_);
    auto it = subs_.find(sid);
    return it == subs_.end() ? nullptr : it->second;
  };
  if (type == "ready") {
    attempt = 0;
    failures_.store(0);
    std::lock_guard<std::mutex> lock(mu_);
    connected_.store(true);
    last_refusal_ = nullptr;
    outbox_.clear();
    for (auto& [sid, sub] : subs_) outbox_.push_back(sub->frame.dump());
    return;
  }
  if (type == "subscribed") {
    if (auto sub = find(id)) {
      std::lock_guard<std::mutex> lock(sub->mu);
      if (sub->waiting && !sub->answered) sub->answered = true;
      sub->cv.notify_all();
    }
    return;
  }
  if (type == "event") {
    auto sub = find(field("subscription"));
    auto ev = frame.find("event");
    if (sub && ev != frame.end() && ev->is_object()) deliver(sub, Event::from_json(*ev));
    return;
  }
  if (type == "command") {
    auto c = frame.find("command");
    if (c != frame.end() && c->is_object()) impl_->commands.deliver(*c);
    return;
  }
  if (type == "error") {
    auto err = subscribe_error(field("code"), field("message"));
    auto sub = find(id);
    if (!sub) {
      impl_->log(LogLevel::Error, "live connection error: " + field("code") + " " + field("message"));
      return;
    }
    bool answered = false;
    {
      std::lock_guard<std::mutex> lock(sub->mu);
      if (sub->waiting && !sub->answered) {
        sub->answered = true;
        sub->answer = err;
        answered = true;
      }
    }
    sub->cv.notify_all();
    if (!answered) {
      // Refused after a reconnect, e.g. the permission was removed meanwhile.
      {
        std::lock_guard<std::mutex> lock(mu_);
        subs_.erase(sub->id);
      }
      end_subscription(*sub, err);
    }
  }
}

void Live::deliver(const std::shared_ptr<SubState>& sub, Event ev) {
  std::unique_lock<std::mutex> lock(sub->mu);
  sub->cv.wait(lock, [&] { return sub->ended || stop_.load() || sub->buffer.size() < sub->capacity; });
  if (sub->ended || sub->buffer.size() >= sub->capacity) return;
  sub->buffer.push_back(std::move(ev));
  lock.unlock();
  sub->cv.notify_all();
}

void Live::refuse_waiting(std::exception_ptr err) {
  try {
    std::rethrow_exception(err);
  } catch (const Error& e) {
    impl_->log(LogLevel::Error, std::string("live connection refused: ") + e.what());
  }
  std::lock_guard<std::mutex> lock(mu_);
  last_refusal_ = err;
  for (auto& [sid, sub] : subs_) {
    {
      std::lock_guard<std::mutex> sl(sub->mu);
      if (!sub->waiting || sub->answered) continue;
      sub->answered = true;
      sub->answer = err;
    }
    sub->cv.notify_all();
  }
}

Subscription Live::subscribe(const std::string& kind, const std::string& stream, const SubscribeOptions& options) {
  start();
  auto sub = std::make_shared<SubState>();
  sub->id = "s-" + random_key().substr(0, 12);
  sub->stream = stream;
  sub->capacity = impl_->config.subscription_buffer;
  sub->frame = {{"op", "subscribe"},       {"id", sub->id},
                {"stream", stream},        {"kind", kind},
                {"device_id", options.device_id}, {"application", options.application}};
  sub->waiting = true;
  {
    std::lock_guard<std::mutex> lock(mu_);
    if (stop_.load()) throw ClosedError("closed", "The client is closed");
    if (subs_.size() >= kMaxSubscriptions) {
      throw ValidationError("too_many_subscriptions", "At most " + std::to_string(kMaxSubscriptions) + " subscriptions per client");
    }
    subs_[sub->id] = sub;
    if (connected_.load()) outbox_.push_back(sub->frame.dump());
    // The connection was refused before: dial again now, so this subscribe gets
    // the answer at once (a refusal again, or success if the token was fixed).
    if (last_refusal_) retry_now_ = true;
  }
  wake();
  std::exception_ptr refused;
  {
    std::unique_lock<std::mutex> lock(sub->mu);
    bool answered = sub->cv.wait_for(lock, impl_->config.timeout, [&] { return sub->answered; });
    sub->waiting = false;  // a refusal from now on ends the subscription instead
    if (!answered) {
      lock.unlock();
      impl_->log(LogLevel::Warn, "subscription to " + stream + " not confirmed yet; it becomes active when MeteorCloud is reachable");
    } else {
      refused = sub->answer;
    }
  }
  if (refused) {
    remove(sub->id);
    end_subscription(*sub, refused);
    std::rethrow_exception(refused);
  }
  return Subscription(shared_from_this(), sub);
}

void Live::remove(const std::string& id) {
  bool sent = false;
  {
    std::lock_guard<std::mutex> lock(mu_);
    if (subs_.erase(id) == 0) return;
    if (connected_.load() && !stop_.load()) {
      outbox_.push_back(Json{{"op", "unsubscribe"}, {"id", id}}.dump());
      sent = true;
    }
  }
  if (sent) wake();
}

void Live::close() {
  std::map<std::string, std::shared_ptr<SubState>> subs;
  {
    std::lock_guard<std::mutex> lock(mu_);
    stop_.store(true);
    subs.swap(subs_);
  }
  for (auto& [id, s] : subs) end_subscription(*s, nullptr);
  wake();
  if (thread_.joinable() && thread_.get_id() != std::this_thread::get_id()) thread_.join();
  if (wake_fd_ >= 0) {
    ::close(wake_fd_);
    wake_fd_ = -1;
  }
}

}  // namespace detail

Subscription::Subscription(std::shared_ptr<detail::Live> live, std::shared_ptr<detail::SubState> state)
    : live_(std::move(live)), state_(std::move(state)) {}
Subscription::Subscription(Subscription&&) noexcept = default;
Subscription& Subscription::operator=(Subscription&& o) noexcept {
  if (this != &o) {
    if (state_) close();
    live_ = std::move(o.live_);
    state_ = std::move(o.state_);
  }
  return *this;
}
Subscription::~Subscription() {
  if (state_) close();
}

const std::string& Subscription::id() const { return state_->id; }
const std::string& Subscription::stream() const { return state_->stream; }

std::optional<Event> Subscription::next(std::optional<std::chrono::milliseconds> timeout) {
  std::unique_lock<std::mutex> lock(state_->mu);
  auto ready = [&] { return !state_->buffer.empty() || state_->ended; };
  if (timeout) {
    if (!state_->cv.wait_for(lock, *timeout, ready)) return std::nullopt;
  } else {
    state_->cv.wait(lock, ready);
  }
  if (!state_->buffer.empty()) {
    Event ev = std::move(state_->buffer.front());
    state_->buffer.pop_front();
    lock.unlock();
    state_->cv.notify_all();  // a delivery may wait for space
    return ev;
  }
  if (state_->error) std::rethrow_exception(state_->error);
  throw ClosedError("closed", "The subscription is closed");
}

void Subscription::close() {
  live_->remove(state_->id);
  detail::end_subscription(*state_, nullptr);
}

bool Subscription::closed() const {
  std::lock_guard<std::mutex> lock(state_->mu);
  return state_->ended;
}

std::exception_ptr Subscription::error() const {
  std::lock_guard<std::mutex> lock(state_->mu);
  return state_->error;
}

}  // namespace meteorcloud
