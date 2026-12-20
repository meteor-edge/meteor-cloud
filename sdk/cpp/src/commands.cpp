#include "meteorcloud/commands.hpp"

#include <condition_variable>
#include <deque>
#include <map>
#include <mutex>
#include <set>
#include <thread>
#include <vector>

#include "client_impl.hpp"
#include "util.hpp"

namespace meteorcloud {

namespace detail {

namespace {
thread_local bool handler_thread = false;
constexpr int kMaxRunning = 8;
constexpr std::size_t kMaxFinished = 1000;
constexpr std::chrono::milliseconds kExtraDrain{5000};
}  // namespace

struct Outcome {
  std::string status;  // succeeded or failed
  std::optional<Json> result;
  std::string error;
};

struct CommandsState {
  mutable std::mutex mu;
  std::condition_variable cv;
  std::map<std::string, CommandHandler> handlers;
  std::deque<Command> queue;
  std::set<std::string> busy;  // queued or running
  std::map<std::string, Outcome> finished;
  std::deque<std::string> finished_order;
  bool started = false;
  bool closing = false;
  bool catch_up = false;  // poll once: commands sent after "ready" were dropped before start
  int running = 0;
  std::thread poller;
  std::vector<std::thread> workers;
};

bool on_handler_thread() { return handler_thread; }

/** Cuts s to at most n bytes without splitting a UTF-8 character. */
std::string utf8_prefix(const std::string& s, std::size_t n) {
  if (s.size() <= n) return s;
  std::size_t end = n;
  while (end > 0 && (static_cast<unsigned char>(s[end]) & 0xC0) == 0x80) end--;
  return s.substr(0, end);
}

}  // namespace detail

namespace {

std::string command_path(const std::string& id) { return "/v1/commands/" + detail::url_encode(id); }

bool refusal(const Error& e) {
  switch (e.kind()) {
    case ErrorKind::Authentication:
    case ErrorKind::Permission:
    case ErrorKind::NotFound:
    case ErrorKind::Validation:
      return true;
    default:
      return false;
  }
}

}  // namespace

Commands::Commands(detail::ClientImpl* impl) : impl_(impl), state_(std::make_unique<detail::CommandsState>()) {}

Commands::~Commands() { join(); }

void Commands::join() {
  {
    std::lock_guard<std::mutex> lock(state_->mu);
    state_->closing = true;
  }
  state_->cv.notify_all();
  if (state_->poller.joinable()) state_->poller.join();
  for (auto& w : state_->workers) {
    if (w.joinable()) w.join();
  }
}

Command Commands::send(const std::string& application, const std::string& name, const Json& payload,
                       const SendOptions& options) {
  impl_->check_open();
  detail::check_data(payload);
  Json body = {{"application", application},
               {"name", name},
               {"payload", payload},
               {"idempotency_key", options.idempotency_key.empty() ? detail::random_key() : options.idempotency_key}};
  if (!options.device_id.empty()) body["device_id"] = options.device_id;
  if (options.timeout.count() > 0) body["timeout_seconds"] = options.timeout.count();
  if (options.expires_in.count() > 0) body["expires_in_seconds"] = options.expires_in.count();
  if (options.max_attempts > 0) body["max_attempts"] = options.max_attempts;
  return Command::from_json(impl_->http.request("POST", "/v1/commands", {}, body));
}

Command Commands::get(const std::string& id) {
  impl_->check_open();
  return Command::from_json(impl_->http.request("GET", command_path(id)));
}

Command Commands::wait(const std::string& id, std::optional<std::chrono::milliseconds> timeout) {
  using clock = std::chrono::steady_clock;
  const auto deadline = timeout ? std::optional<clock::time_point>(clock::now() + *timeout) : std::nullopt;
  std::chrono::milliseconds pause{200};
  for (;;) {
    Command c = get(id);
    if (c.done()) return c;
    auto nap = pause;
    if (deadline) {
      auto left = std::chrono::duration_cast<std::chrono::milliseconds>(*deadline - clock::now());
      if (left.count() <= 0) {
        throw CommandTimeoutError("wait_timeout", "Command " + id + " is still " + c.state + " after " +
                                                      std::to_string(timeout->count()) + " ms",
                                  c);
      }
      nap = std::min(nap, left);
    }
    if (!impl_->http.wait(nap)) throw ClosedError("closed", "The client is closed");
    pause = std::min(std::chrono::milliseconds(pause.count() * 3 / 2), std::chrono::milliseconds(2000));
  }
}

Json Commands::call(const std::string& application, const std::string& name, const Json& payload,
                    const CallOptions& options) {
  auto timeout = options.timeout.count() > 0 ? options.timeout : std::chrono::seconds(60);
  SendOptions s;
  s.device_id = options.device_id;
  s.timeout = timeout;
  s.expires_in = timeout;
  Command sent = send(application, name, payload, s);
  Command c = wait(sent.id, std::chrono::duration_cast<std::chrono::milliseconds>(timeout + std::chrono::seconds(15)));
  if (c.state != "SUCCEEDED") {
    throw CommandError(detail::lower(c.state), c.error.empty() ? "Command ended as " + c.state : c.error, c);
  }
  return c.result.value_or(Json::object());
}

void Commands::handle(const std::string& name, CommandHandler handler) {
  std::lock_guard<std::mutex> lock(state_->mu);
  state_->handlers[name] = std::move(handler);
}

bool Commands::closing() const {
  std::lock_guard<std::mutex> lock(state_->mu);
  return state_->closing;
}

namespace {

using detail::Outcome;

/** The runtime of the handlers: polling, the work queue and acknowledgements. */
class Engine {
  struct Skip {};

 public:
  Engine(detail::ClientImpl* impl, detail::CommandsState& st) : impl_(impl), st_(st) {}

  void poll() {
    for (;;) {
      {
        std::lock_guard<std::mutex> lock(st_.mu);
        if (st_.closing) return;
      }
      try {
        // Commands arrive over the live connection; polling only covers the time it is down.
        bool once;
        {
          std::lock_guard<std::mutex> lock(st_.mu);
          once = st_.catch_up;
          st_.catch_up = false;
        }
        if (!once && !impl_->live->down()) throw Skip{};
        Json answer = impl_->http.request("GET", "/v1/commands/pending");
        if (answer.is_object() && answer.contains("commands") && answer["commands"].is_array()) {
          for (const auto& raw : answer["commands"]) offer(Command::from_json(raw));
        }
      } catch (const Skip&) {
      } catch (const ClosedError&) {
        return;
      } catch (const Error& e) {
        impl_->log(LogLevel::Warn, std::string("polling for commands failed: ") + e.what());
      }
      std::unique_lock<std::mutex> lock(st_.mu);
      st_.cv.wait_for(lock, impl_->config.poll_interval, [this] { return st_.closing; });
    }
  }

  void work() {
    detail::handler_thread = true;
    for (;;) {
      Command cmd;
      {
        std::unique_lock<std::mutex> lock(st_.mu);
        st_.cv.wait(lock, [this] { return st_.closing || !st_.queue.empty(); });
        // Closing: queued commands stay unacknowledged and MeteorCloud delivers them again.
        if (st_.closing) return;
        cmd = std::move(st_.queue.front());
        st_.queue.pop_front();
        st_.running++;
      }
      try {
        process(cmd);
      } catch (const std::exception& e) {
        impl_->log(LogLevel::Error, "command handling failed: " + cmd.id + ": " + e.what());
      }
      {
        std::lock_guard<std::mutex> lock(st_.mu);
        st_.running--;
        st_.busy.erase(cmd.id);
      }
      st_.cv.notify_all();
    }
  }

 private:
  void offer(Command cmd) {
    {
      std::lock_guard<std::mutex> lock(st_.mu);
      if (st_.closing || cmd.id.empty() || st_.busy.count(cmd.id)) return;
      st_.busy.insert(cmd.id);
      st_.queue.push_back(std::move(cmd));
    }
    st_.cv.notify_all();
  }

  void process(const Command& cmd) {
    CommandHandler handler;
    std::optional<Outcome> again;
    {
      std::lock_guard<std::mutex> lock(st_.mu);
      auto done = st_.finished.find(cmd.id);
      if (done != st_.finished.end()) {
        again = done->second;
      } else {
        auto it = st_.handlers.find(cmd.name);
        if (it == st_.handlers.end()) it = st_.handlers.find("*");
        if (it != st_.handlers.end()) handler = it->second;
      }
    }
    if (again) {
      // Delivered again because the final acknowledgement was lost: repeat it, do not run twice.
      ack(cmd.id, again->status, again->result, again->error);
      return;
    }
    Outcome outcome;
    if (!handler) {
      if (!received(cmd)) return;
      outcome = {"failed", std::nullopt, "This application has no handler for command \"" + cmd.name + "\""};
    } else {
      // The worker is this command's slot; "received" starts its time limit, so it comes now, not when queued.
      if (!received(cmd)) return;
      ack(cmd.id, "executing");
      outcome = run(handler, cmd);
    }
    {
      std::lock_guard<std::mutex> lock(st_.mu);
      st_.finished[cmd.id] = outcome;
      st_.finished_order.push_back(cmd.id);
      while (st_.finished_order.size() > detail::kMaxFinished) {
        st_.finished.erase(st_.finished_order.front());
        st_.finished_order.pop_front();
      }
    }
    ack(cmd.id, outcome.status, outcome.result, outcome.error);
  }

  Outcome run(const CommandHandler& handler, const Command& cmd) {
    Json value;
    try {
      value = handler(cmd);
    } catch (const std::exception& e) {
      impl_->log(LogLevel::Warn, "command handler failed: " + cmd.name + " " + cmd.id + ": " + e.what());
      return {"failed", std::nullopt, e.what()};
    } catch (...) {
      impl_->log(LogLevel::Warn, "command handler failed: " + cmd.name + " " + cmd.id);
      return {"failed", std::nullopt, "the handler threw an unknown exception"};
    }
    if (value.is_null()) return {"succeeded", std::nullopt, ""};
    Json result = value.is_object() ? value : Json{{"value", value}};
    try {
      detail::check_data(result);
    } catch (const Error& e) {
      return {"failed", std::nullopt, std::string("the handler's result is not JSON: ") + e.what()};
    }
    return {"succeeded", result, ""};
  }

  /**
   * Tells MeteorCloud the command arrived; false means do not run it. Only a
   * clear refusal stops it: when the answer is lost the service may have
   * recorded the receipt and will not send the command again, so it runs. When
   * the answer shows it already moved past RECEIVED (an instance is executing
   * or finished it, or it timed out), it does not run.
   */
  bool received(const Command& cmd) {
    {
      std::lock_guard<std::mutex> lock(st_.mu);
      if (st_.closing) return false;  // leave it for the next connection
    }
    Json answer;
    try {
      answer = ack_raw(cmd.id, "received", std::nullopt, "");
    } catch (const ClosedError&) {
      return false;
    } catch (const Error& e) {
      if (refusal(e)) {
        impl_->log(LogLevel::Warn, "command " + cmd.id + " refused by MeteorCloud (" + e.code() + "); not running it");
        return false;
      }
      impl_->log(LogLevel::Warn, "command " + cmd.id + " receipt not confirmed (" + e.code() + "); running it anyway");
      return true;
    }
    std::string state = answer.is_object() && answer.contains("state") && answer["state"].is_string()
                            ? answer["state"].get<std::string>()
                            : "";
    if (!state.empty() && state != "RECEIVED") {
      impl_->log(LogLevel::Warn, "command " + cmd.id + " already " + state + " on MeteorCloud; not running it");
      return false;
    }
    return true;
  }

  void ack(const std::string& id, const std::string& status, const std::optional<Json>& result = std::nullopt,
           const std::string& error = "") {
    try {
      ack_raw(id, status, result, error);
    } catch (const ValidationError& e) {
      impl_->log(LogLevel::Warn, "command " + id + " acknowledgement " + status + " refused: " + e.what());
      // A final answer MeteorCloud refuses (a result too large, say) must still end the command.
      if (status == "succeeded" || status == "failed") {
        try {
          ack_raw(id, "failed", std::nullopt, "the handler's answer could not be reported: " + e.code());
        } catch (const Error& again) {
          impl_->log(LogLevel::Warn, "command " + id + " acknowledgement failed: " + again.what());
        }
      }
    } catch (const Error& e) {
      impl_->log(LogLevel::Warn, "command " + id + " acknowledgement " + status + " failed: " + e.what());
    }
  }

  Json ack_raw(const std::string& id, const std::string& status, const std::optional<Json>& result,
               const std::string& error) {
    Json body = {{"status", status}};
    if (result) body["result"] = *result;
    if (!error.empty()) body["error"] = detail::utf8_prefix(error, 2000);
    // Text from a handler need not be valid UTF-8: replace what is not, so the answer can be sent.
    body = Json::parse(body.dump(-1, ' ', false, Json::error_handler_t::replace));
    // The transport stays open while the client drains, so a handler that
    // finishes during close still reports its result.
    return impl_->http.request("POST", command_path(id) + "/ack", {}, body);
  }

  detail::ClientImpl* impl_;
  detail::CommandsState& st_;
};

}  // namespace

void Commands::start() {
  std::lock_guard<std::mutex> lock(state_->mu);
  if (state_->started || state_->closing || state_->handlers.empty()) return;
  state_->started = true;
  state_->catch_up = impl_->live->connected();
  auto engine = std::make_shared<Engine>(impl_, *state_);
  state_->poller = std::thread([engine] { engine->poll(); });
  for (int i = 0; i < detail::kMaxRunning; i++) state_->workers.emplace_back([engine] { engine->work(); });
}

void Commands::deliver(const Json& raw) {
  Command cmd = Command::from_json(raw);
  {
    std::lock_guard<std::mutex> lock(state_->mu);
    // Not taking commands (no handlers, not started, or closing): MeteorCloud delivers them again.
    if (!state_->started || state_->closing || state_->handlers.empty()) return;
    if (cmd.id.empty() || state_->busy.count(cmd.id)) return;
    state_->busy.insert(cmd.id);
    state_->queue.push_back(std::move(cmd));
  }
  state_->cv.notify_all();
}

void Commands::stop() {
  {
    std::lock_guard<std::mutex> lock(state_->mu);
    state_->closing = true;
  }
  state_->cv.notify_all();
}

void Commands::drain(std::chrono::milliseconds timeout) {
  std::unique_lock<std::mutex> lock(state_->mu);
  state_->closing = true;
  state_->cv.notify_all();
  auto idle = [this] { return state_->running == 0; };
  if (!state_->cv.wait_for(lock, timeout, idle)) {
    impl_->log(LogLevel::Warn, "closing: " + std::to_string(state_->running) + " command handler(s) still running");
    state_->cv.wait_for(lock, detail::kExtraDrain, idle);
  }
}

}  // namespace meteorcloud
