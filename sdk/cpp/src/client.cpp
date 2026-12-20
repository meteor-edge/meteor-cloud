#include <signal.h>

#include <iostream>

#include "client_impl.hpp"

namespace meteorcloud {

Logger silent_logger() {
  return [](LogLevel, const std::string&) {};
}

namespace {
Logger stderr_logger() {
  return [](LogLevel level, const std::string& msg) {
    if (level == LogLevel::Warn) std::cerr << "meteorcloud: warning: " << msg << "\n";
    if (level == LogLevel::Error) std::cerr << "meteorcloud: error: " << msg << "\n";
  };
}

std::atomic<bool> stop_signal{false};
void on_stop_signal(int) { stop_signal.store(true); }

Config validated(Config c) {
  c.validate();
  return c;
}
}  // namespace

namespace detail {
ClientImpl::ClientImpl(Config c, Logger l)
    : config(validated(std::move(c))),
      log(l ? std::move(l) : stderr_logger()),
      tokens(config.token, config.token_file),
      http(config, tokens, log),
      telemetry(this, "telemetry"),
      events(this, "event"),
      inference(this, "inference"),
      commands(this),
      live(std::make_shared<Live>(this)) {}

void ClientImpl::close() {
  if (on_handler_thread()) {
    closing.store(true);
    commands.stop();
    return;
  }
  std::lock_guard<std::mutex> lock(close_mu);
  if (close_done) return;
  closing.store(true);
  // Running handlers get time to finish and can still use the client meanwhile.
  commands.drain(kDrainTimeout);
  closed.store(true);
  live->close();
  http.close();
  commands.join();
  close_done = true;
}
}  // namespace detail

Client::Client(Config config, Logger logger) : impl_(std::make_unique<detail::ClientImpl>(std::move(config), std::move(logger))) {}
Client Client::from_env(Logger logger) { return Client(Config::from_env(), std::move(logger)); }
Client::~Client() {
  if (impl_) close();
}
Client::Client(Client&&) noexcept = default;
Client& Client::operator=(Client&&) noexcept = default;

const Config& Client::config() const { return impl_->config; }
Streams& Client::telemetry() { return impl_->telemetry; }
Streams& Client::events() { return impl_->events; }
Streams& Client::inference() { return impl_->inference; }

Identity Client::whoami() {
  impl_->check_open();
  return Identity::from_json(impl_->http.request("GET", "/v1/whoami"));
}

Commands& Client::commands() { return impl_->commands; }

void Client::start() {
  impl_->check_open();
  impl_->commands.start();
  impl_->live->start();
}

bool Client::connected() const { return impl_->live->connected(); }

void Client::run(bool handle_signals) {
  start();
  struct sigaction act {}, old_int {}, old_term {};
  if (handle_signals) {
    stop_signal.store(false);
    act.sa_handler = on_stop_signal;
    sigemptyset(&act.sa_mask);
    sigaction(SIGINT, &act, &old_int);
    sigaction(SIGTERM, &act, &old_term);
  }
  while (!impl_->closing.load() && !(handle_signals && stop_signal.load())) {
    impl_->http.wait(std::chrono::milliseconds(100));
  }
  if (handle_signals) {
    sigaction(SIGINT, &old_int, nullptr);
    sigaction(SIGTERM, &old_term, nullptr);
  }
  close();
}

void Client::close() { impl_->close(); }

}  // namespace meteorcloud
